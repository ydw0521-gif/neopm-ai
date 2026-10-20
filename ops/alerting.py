"""独立扫描四类故障；来源读取失败时保留原告警，不把采集故障当作恢复。"""
from datetime import timedelta
from types import SimpleNamespace

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .alert_models import AlertRule, MonitorAlert
from .central import build_query, event_data, fetch_loki, literal, systems_for
from .models import RuntimeLog


def configured_systems():
    return systems_for(SimpleNamespace(is_authenticated=True, is_superuser=True))


def scope_key(system, tenant_id):
    return f'{system["id"]}:{tenant_id if system["tenant_mode"] == "ai" else "system"}'


def records_for(rule, system, start, end):
    if system['backend'] == 'local':
        queryset = RuntimeLog.objects.filter(tenant_id=rule.tenant_id, created_at__gte=start, created_at__lte=end)
        if rule.service:
            queryset = queryset.filter(metadata__service=rule.service)
        if rule.event_codes:
            queryset = queryset.filter(event_code__in=rule.event_codes)
        return [dict(id=str(row.pk), created_at=row.created_at.isoformat(), level=row.level,
                     event_code=row.event_code, task_id=str(row.task_id) if row.task_id else '',
                     request_id=str(row.request_id) if row.request_id else '')
                for row in queryset.order_by('-created_at', '-id')[:5000]]
    if system['backend'] in ('file', 'docker'):
        from .file_sources import read_files
        from .docker_sources import read_docker
        reader = read_docker if system['backend'] == 'docker' else read_files
        result = reader(system, {'service': rule.service}, start, end, limit=5000)
        if result['scan_truncated'] or result['has_more']:
            # 不完整窗口不能被解释为成功恢复或漏执行。
            raise ValueError('log_window_incomplete')
        return [{'id': row['timestamp'], 'created_at': row['created_at'], 'level': row['level'],
                 'event_code': row['event_code'], 'task_id': row['task_id'], 'request_id': row['request_id']}
                for row in result['items'] if not rule.event_codes or row['event_code'] in rule.event_codes]
    values = {'scope': 'tenant' if system['tenant_mode'] == 'ai' else 'all', 'hide_reads': False, 'problems': False}
    if rule.service:
        values['service'] = rule.service
    query = build_query(system, values, rule.tenant_id)
    if rule.event_codes:
        # 只接受服务端验证过的事件名，不接收浏览器 LogQL。
        if ' | json' not in query:
            query += ' | json | __error__=""'
        query += ' | (' + ' or '.join('event_code=' + literal(code) for code in rule.event_codes) + ')'
    params = {'query': query, 'start': str(int(start.timestamp() * 1000000) * 1000),
              'end': str(int(end.timestamp() * 1000000) * 1000), 'direction': 'backward', 'limit': 5000}
    streams = fetch_loki(params, system['loki_tenant'])
    if not isinstance(streams, list):
        raise ValueError('invalid_streams')
    rows = []
    for stream in streams:
        if stream['stream'].get('system') != system['id']:
            continue
        for stamp, line, *_ in stream['values']:
            event = event_data(stamp, line, stream['stream'], system)
            payload = event['payload']
            # 在固定 Loki 空间之外再次核对系统、租户、事件和服务。
            if system['tenant_mode'] == 'ai' and str(payload.get('tenant_id')) != str(rule.tenant_id):
                continue
            if rule.service and event['service'] != rule.service:
                continue
            if rule.event_codes and event['event_code'] not in rule.event_codes:
                continue
            created = parse_datetime(event['created_at'])
            if not start <= created <= end:
                continue
            rows.append({'id': event['timestamp'], 'created_at': event['created_at'], 'level': event['level'],
                         'event_code': event['event_code'], 'task_id': event['task_id'], 'request_id': event['request_id']})
    return sorted(rows, key=lambda row: (row['created_at'], row['id']), reverse=True)[:5000]


def outcome(row):
    if row['level'] in ('ERROR', 'CRITICAL') or row['event_code'].endswith(('.failed', '.timed_out', '.unhandled')):
        return 'failure'
    if row['event_code'].endswith(('.completed', '.succeeded', '.success', '.ready')):
        return 'success'
    return None


def evaluate(rule, system, now, active):
    if rule.kind == 'timeout':
        # 本服务只查询自己的 AI 任务；不读取 Our 的业务表或用户空间。
        if rule.system_id != 'neopm-ai':
            raise ValueError('task_monitor_unavailable')
        from ai.models import AnalysisTask
        running = AnalysisTask.objects.filter(tenant_id=rule.tenant_id, status__in=['running', 'cancelling'],
            started_at__gte=rule.enabled_since, started_at__lte=now - timedelta(seconds=rule.timeout_seconds))
        task = running.order_by('started_at').first()
        return (bool(task), int((now - task.started_at).total_seconds()) if task else 0,
                rule.timeout_seconds, {'task_id': str(task.pk)} if task else {}, False)

    window = rule.interval_seconds + rule.grace_seconds if rule.kind == 'missed' else rule.window_seconds
    start = max(rule.enabled_since, now - timedelta(seconds=window))
    records = records_for(rule, system, start, now)
    if rule.kind == 'missed':
        successful = next((row for row in records if outcome(row) == 'success'), None)
        elapsed = int((now - rule.enabled_since).total_seconds())
        return (successful is None and elapsed >= window, window if successful is None else 0,
                window, {'event_codes': rule.event_codes, 'interval_seconds': rule.interval_seconds,
                         'grace_seconds': rule.grace_seconds}, bool(successful))

    outcomes = [(row, outcome(row)) for row in records if outcome(row)]
    if not outcomes:
        return (bool(active), active.actual if active else 0, active.threshold if active else 1,
                active.evidence if active else {}, False)
    latest, state = outcomes[0]
    evidence = {key: latest[key] for key in ('id', 'created_at', 'event_code', 'task_id', 'request_id')}
    if rule.kind == 'critical_failure':
        return state == 'failure', int(state == 'failure'), 1, evidence, state == 'success'
    count = 0
    for row, state in outcomes:
        if state == 'success':
            break
        count += 1
    firing = count >= rule.threshold or (active is not None and outcomes[0][1] == 'failure')
    return firing, max(count, active.actual if active and firing else 0), rule.threshold, evidence, outcomes[0][1] == 'success'


@transaction.atomic
def scan_rule(pk, now=None):
    now = now or timezone.now()
    rule = AlertRule.objects.select_for_update().get(pk=pk)
    active = rule.alerts.filter(state='firing').first()
    if not rule.is_enabled:
        if active:
            active.state = 'disabled'; active.resolved_at = now
            active.save(update_fields=['state', 'resolved_at'])
        return {'created': 0, 'recovered': 0}
    if rule.tenant_id is not None:
        from accounts.models import Tenant
        if not Tenant.objects.filter(pk=rule.tenant_id, is_active=True).exists():
            if active:
                active.state = 'disabled'; active.resolved_at = now
                active.save(update_fields=['state', 'resolved_at'])
            rule.enabled_since = now
            rule.save(update_fields=['enabled_since'])
            return {'created': 0, 'recovered': 0}
    system = configured_systems().get(rule.system_id)
    if system is None:
        raise ValueError('source_unavailable')
    firing, actual, threshold, evidence, success = evaluate(rule, system, now, active)
    created = recovered = 0
    if firing:
        if active is None:
            active = MonitorAlert.objects.create(rule=rule, kind=rule.kind, actual=actual, threshold=threshold, evidence=evidence,
                title=rule.name, severity='critical' if rule.kind in ('critical_failure', 'missed') else 'warning',
                first_seen_at=now, last_seen_at=now)
            created = 1
        else:
            active.actual = actual; active.threshold = threshold; active.evidence = evidence; active.last_seen_at = now
            active.save(update_fields=['actual', 'threshold', 'evidence', 'last_seen_at'])
    elif active is not None and (success or rule.kind == 'timeout'):
        active.state = 'recovered'; active.resolved_at = now
        active.save(update_fields=['state', 'resolved_at'])
        recovered = 1
    rule.last_checked_at = now; rule.last_successful_check_at = now; rule.last_error = ''
    rule.save(update_fields=['last_checked_at', 'last_successful_check_at', 'last_error'])
    return {'created': created, 'recovered': recovered}


def scan_rules(queryset=None):
    queryset = queryset if queryset is not None else AlertRule.objects.filter(is_enabled=True)
    result = {'checked': 0, 'created': 0, 'recovered': 0, 'errors': 0}
    for pk in list(queryset.values_list('pk', flat=True)):
        try:
            current = scan_rule(pk)
            result['checked'] += 1
            for key, value in current.items():
                result[key] += value
        except Exception:
            # 错误只暴露固定诊断；上游正文、网络地址和凭证均不进入页面。
            AlertRule.objects.filter(pk=pk).update(last_checked_at=timezone.now(), last_error='检查失败，请检查日志来源、采集服务和规则配置。')
            result['errors'] += 1
    return result
