// 在目标服务器的 Linux Docker 节点执行；生产配置保留在部署目录 .env。
pipeline {
  agent { label 'ai-deploy' }
  options {
    disableConcurrentBuilds()
    timestamps()
    timeout(time: 40, unit: 'MINUTES')
    skipDefaultCheckout(true)
    buildDiscarder(logRotator(numToKeepStr: '20'))
  }
  parameters {
    string(name: 'DEPLOY_DIR', defaultValue: '/opt/apps/neopm_ai', description: '宿主机持久部署目录，预先配置独立 .env')
    string(name: 'PRODUCTION_BRANCH', defaultValue: 'master', description: '仅此分支允许发布；main 仓库请修改此值')
    booleanParam(name: 'DEPLOY_ENABLED', defaultValue: true, description: '生产分支通过测试后发布；关闭时只测试和构建')
    booleanParam(name: 'WITH_DOCLING', defaultValue: true, description: '镜像包含本地 Docling SDK；PDF/OCR 模型需另行准备')
    booleanParam(name: 'DOCLING_DOWNLOAD_MODELS', defaultValue: false, description: '构建时下载 PDF/OCR 模型到镜像，首次构建较慢；依赖 WITH_DOCLING')
  }
  stages {
    stage('Checkout') {
      steps {
        script {
          def checkoutInfo = checkout scm
          def branch = (env.BRANCH_NAME ?: checkoutInfo.GIT_BRANCH ?: checkoutInfo.GIT_LOCAL_BRANCH ?: '')
            .replaceFirst(/^refs\/heads\//, '').replaceFirst(/^refs\/remotes\/origin\//, '').replaceFirst(/^origin\//, '')
          env.APP_VERSION = sh(returnStdout: true, script: 'git rev-parse --short=12 HEAD').trim()
          env.AI_APP_IMAGE = "neopm-ai:${env.APP_VERSION}-${env.BUILD_NUMBER}"
          env.DEPLOY_PRODUCTION = (branch == params.PRODUCTION_BRANCH && params.DEPLOY_ENABLED) ? 'true' : 'false'
          writeFile(file: '.ci-build-metadata.txt', text: "revision=${env.APP_VERSION}\nbranch=${branch}\nimage=${env.AI_APP_IMAGE}\ndeploy=${env.DEPLOY_PRODUCTION}\n")
        }
      }
    }
    stage('Build') {
      steps {
        sh '''
          set -eu
          docker info >/dev/null
          docker compose version
          docker build --pull --build-arg WITH_DOCLING="$WITH_DOCLING" \
            --build-arg DOCLING_DOWNLOAD_MODELS="$DOCLING_DOWNLOAD_MODELS" \
            --label "org.opencontainers.image.revision=$APP_VERSION" --tag "$AI_APP_IMAGE" .
        '''
      }
    }
    stage('Test') {
      steps {
        // 独立账号、旧模块替身、合同业务替身分别测试；不接生产或外部模型。
        sh '''
          set -eu
          if [ "$WITH_DOCLING" = "true" ]; then
            docker run --rm --network none -e HF_HUB_OFFLINE=1 "$AI_APP_IMAGE" \
              python scripts/ci/docling_smoke.py
          fi
          docker run --rm --network none -e NEOPM_AI_ENV=ci "$AI_APP_IMAGE" \
            python manage.py test accounts --settings=config.test_settings --noinput
          docker run --rm --network none -e NEOPM_AI_ENV=ci "$AI_APP_IMAGE" \
            python manage.py test ai.tests --settings=ai.tests.settings --noinput
          docker run --rm --network none -e NEOPM_AI_ENV=ci "$AI_APP_IMAGE" \
            python manage.py test contract_tests --settings=config.contract_test_settings --noinput
          docker run --rm --network none -e NEOPM_AI_ENV=ci "$AI_APP_IMAGE" \
            python manage.py makemigrations --check --dry-run --settings=config.test_settings
        '''
      }
    }
    stage('Deploy') {
      when { expression { env.DEPLOY_PRODUCTION == 'true' } }
      steps { sh 'bash scripts/ci/deploy.sh' }
    }
  }
  post {
    success { echo '后端测试和构建通过；发布状态见 Deploy 阶段。' }
    failure { echo '流水线失败。若已迁移，请先检查数据库备份与部署记录，再决定恢复方案。' }
    always { archiveArtifacts(artifacts: '.ci-build-metadata.txt', allowEmptyArchive: true, fingerprint: true) }
  }
}
