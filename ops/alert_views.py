"""告警查询沿用日志授权，配置与确认额外要求统一运维权限。"""
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response

from .alert_models import AlertRule, MonitorAlert
from .alerting import scan_rules, scope_key
from .central import systems_for
from .permissions import can_switch_tenant
from .views import OpsView


def ok(data):
    return Response({'result': '1', 'data': data})


class RuleSerializer(serializers.ModelSerializer):
    service = serializers.RegexField(r'^[a-zA-Z0-9_.-]{1,80}$', required=False, allow_blank=True)
    event_codes = serializers.ListField(child=serializers.RegexField(r'^[a-zA-Z0-9_.-]{1,80}$'),
                                       max_length=20, required=False)
    class Meta:
        model = AlertRule
        fields = ['id', 'system_id', 'tenant_id', 'name', 'kind', 'service', 'event_codes', 'threshold',
                  'window_seconds', 'timeout_seconds', 'interval_seconds', 'grace_seconds', 'is_enabled',
                  'enabled_since', 'last_checked_at', 'last_successful_check_at', 'last_error']
        read_only_fields = ['id', 'system_id', 'tenant_id', 'enabled_since', 'last_checked_at',
                            'last_successful_check_at', 'last_error']
        extra_kwargs = {
            'threshold': {'min_value': 2, 'max_value': 1000},
            'window_seconds': {'min_value': 60, 'max_value': 604800},
            'timeout_seconds': {'min_value': 1, 'max_value': 604800},
            'interval_seconds': {'min_value': 60, 'max_value': 604800},
            'grace_seconds': {'min_value': 0, 'max_value': 604800},
        }

    def validate(self, attrs):
        kind = attrs.get('kind', self.instance.kind if self.instance else None)
        codes = attrs.get('event_codes', self.instance.event_codes if self.instance else [])
        enabled = attrs.get('is_enabled', self.instance.is_enabled if self.instance else True)
        if enabled and kind != 'timeout' and not codes:
            raise ValidationError({'event_codes': '请填写需要监控的完成/失败事件，避免不同业务混在一起。'})
        if kind == 'consecutive_failure' and enabled and not any(code.endswith(('.completed', '.succeeded', '.success', '.ready')) for code in codes):
            raise ValidationError({'event_codes': '连续失败规则须包含成功事件，以便识别连续性和恢复。'})
        if kind == 'missed' and enabled and not any(code.endswith(('.completed', '.succeeded', '.success', '.ready')) for code in codes):
            raise ValidationError({'event_codes': '漏执行监控至少需要一个完成或心跳成功事件。'})
        if kind == 'timeout':
            if self.context['system']['id'] != 'neopm-ai':
                raise ValidationError({'kind': '此系统尚未提供任务运行状态，不能检测任务超时。'})
            service = attrs.get('service', self.instance.service if self.instance else '')
            if codes or service:
                raise ValidationError('任务超时直接检查当前 AI 租户的任务状态，无需填写服务或事件。')
        return attrs


class AlertSerializer(serializers.ModelSerializer):
    rule_name = serializers.CharField(source='rule.name')
    system_id = serializers.CharField(source='rule.system_id')
    class Meta:
        model = MonitorAlert
        fields = ['id', 'rule_id', 'rule_name', 'kind', 'system_id', 'state', 'severity', 'title', 'actual',
                  'threshold', 'evidence', 'first_seen_at', 'last_seen_at', 'resolved_at',
                  'acknowledged_at', 'acknowledged_by']


class AlertScopeView(OpsView):
    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        self.system = systems_for(request.user).get(request.query_params.get('system', 'neopm-ai'))
        if self.system is None:
            raise PermissionDenied('无权查看此系统的告警。')
        self.scope_key = scope_key(self.system, self.tenant_id)

    def manage(self):
        if not can_switch_tenant(self.request.user):
            raise PermissionDenied('配置与确认告警需要统一运维权限。')

    def rules(self):
        return AlertRule.objects.filter(scope_key=self.scope_key)

    def alerts(self):
        return MonitorAlert.objects.filter(rule__scope_key=self.scope_key).select_related('rule')


class RuleListView(AlertScopeView):
    def get(self, request):
        return ok({'items': RuleSerializer(self.rules().order_by('-pk'), many=True).data})

    def post(self, request):
        self.manage()
        if self.rules().count() >= 100:
            raise ValidationError('每个系统范围最多配置 100 条规则，请修改或停用已有规则。')
        serializer = RuleSerializer(data=request.data, context={'system': self.system})
        serializer.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                rule = serializer.save(system_id=self.system['id'], scope_key=self.scope_key,
                    tenant_id=self.tenant_id if self.system['tenant_mode'] == 'ai' else None,
                    created_by=request.user.pk, updated_by=request.user.pk)
        except IntegrityError:
            raise ValidationError({'name': '当前系统范围已有同名规则。'}) from None
        return ok(RuleSerializer(rule).data)


class RuleDetailView(AlertScopeView):
    @transaction.atomic
    def patch(self, request, pk):
        self.manage()
        rule = get_object_or_404(self.rules().select_for_update(), pk=pk)
        serializer = RuleSerializer(rule, data=request.data, partial=True, context={'system': self.system})
        serializer.is_valid(raise_exception=True)
        changes = {'updated_by': request.user.pk}
        reset = any(getattr(rule, key) != value for key, value in serializer.validated_data.items())
        if reset:
            changes['enabled_since'] = timezone.now()
        try:
            with transaction.atomic():
                rule = serializer.save(**changes)
        except IntegrityError:
            raise ValidationError({'name': '当前系统范围已有同名规则。'}) from None
        if reset:
            rule.alerts.filter(state='firing').update(state='disabled', resolved_at=timezone.now())
        return ok(RuleSerializer(rule).data)


class ListQuery(serializers.Serializer):
    page = serializers.IntegerField(min_value=1, max_value=10000, default=1)
    page_size = serializers.IntegerField(min_value=1, max_value=100, default=20)
    state = serializers.ChoiceField(choices=['firing', 'recovered', 'disabled'], required=False)
    severity = serializers.ChoiceField(choices=['warning', 'critical'], required=False)
    kind = serializers.ChoiceField(choices=AlertRule.KINDS, required=False)
    acknowledged = serializers.BooleanField(required=False)


class AlertListView(AlertScopeView):
    def get(self, request):
        query = ListQuery(data=request.query_params); query.is_valid(raise_exception=True)
        values = query.validated_data
        queryset = self.alerts()
        for key in ('state', 'severity', 'kind'):
            if key in values:
                queryset = queryset.filter(**{key: values[key]})
        if 'acknowledged' in values:
            queryset = queryset.filter(acknowledged_at__isnull=not values['acknowledged'])
        start = (values['page'] - 1) * values['page_size']
        return ok({'items': AlertSerializer(queryset.order_by('-first_seen_at', '-pk')[start:start + values['page_size']], many=True).data,
                   'total': queryset.count(), 'page': values['page'], 'page_size': values['page_size']})


class AcknowledgeView(AlertScopeView):
    @transaction.atomic
    def post(self, request, pk):
        self.manage()
        alert = get_object_or_404(self.alerts().select_for_update(of=('self',)), pk=pk)
        if alert.acknowledged_at is None:
            alert.acknowledged_at = timezone.now(); alert.acknowledged_by = request.user.pk
            alert.save(update_fields=['acknowledged_at', 'acknowledged_by'])
        return ok(AlertSerializer(alert).data)


class MonitoringSummaryView(AlertScopeView):
    def get(self, request):
        firing = self.alerts().filter(state='firing')
        rules = self.rules().filter(is_enabled=True)
        return ok({'firing': firing.count(), 'critical': firing.filter(severity='critical').count(),
                   'unacknowledged': firing.filter(acknowledged_at__isnull=True).count(),
                   'enabled_rules': rules.count(), 'can_manage': can_switch_tenant(request.user),
                   'checks': list(rules.values('id', 'name', 'last_checked_at', 'last_successful_check_at', 'last_error')),
                   'kinds': [{'id': key, 'name': name} for key, name in AlertRule.KINDS
                             if key != 'timeout' or self.system['id'] == 'neopm-ai']})


class CheckRulesView(AlertScopeView):
    def post(self, request):
        self.manage()
        result = scan_rules(self.rules().filter(is_enabled=True))
        return Response({'result': '0' if result['errors'] else '1', 'data': result,
                         'message': '部分规则检查失败，原有告警已保留，请查看规则检查状态。' if result['errors'] else '检查完成。'},
                        status=503 if result['errors'] else 200)
