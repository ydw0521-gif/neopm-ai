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
    booleanParam(name: 'DEPLOY_ENABLED', defaultValue: true, description: '生产分支通过构建和系统检查后发布；关闭时只构建和检查')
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
    stage('Check') {
      steps {
        // 测试套件仅保留在本地；这里检查真实应用配置和迁移，不连接生产服务。
        sh '''
          set -eu
          echo 'local_tests/ 不随 Git 发布；本次执行系统和迁移检查，未执行本地测试。'
          for command in check 'makemigrations --check --dry-run --noinput'; do
            docker run --rm --network none -e NEOPM_AI_ENV=ci -e DB_ENGINE=sqlite \
              -e DJANGO_SECRET_KEY=ci-isolated-check-only-not-for-deployment-0000000000000000 \
              -e OPS_LOG_ENABLED=false -e OPS_LOG_FILE_ENABLED=false -e OPS_LOG_INDEX_ENABLED=false \
              "$AI_APP_IMAGE" python manage.py $command --settings=config.settings
          done
        '''
      }
    }
    stage('Deploy') {
      when { expression { env.DEPLOY_PRODUCTION == 'true' } }
      steps { sh 'bash scripts/ci/deploy.sh' }
    }
  }
  post {
    success { echo '后端构建和系统检查通过；本地测试未执行，发布状态见 Deploy 阶段。' }
    failure { echo '流水线失败。若已迁移，请先检查数据库备份与部署记录，再决定恢复方案。' }
    always { archiveArtifacts(artifacts: '.ci-build-metadata.txt', allowEmptyArchive: true, fingerprint: true) }
  }
}
