pipeline {
  agent any

  options {
    timestamps()
    disableConcurrentBuilds()
  }

  environment {
    SERVER_ENV_DIR = '/etc/django'
  }

  stages {
    stage('Check deployment branch') {
      steps {
        script {
          if (env.BRANCH_NAME && env.BRANCH_NAME != 'develop') {
            error('Deployment only runs from the develop branch')
          }
        }
      }
    }

    stage('Checkout') {
      steps {
        checkout scm
      }
    }

    stage('Check server env') {
      steps {
        sh '''
          test -r "$SERVER_ENV_DIR/nimbusrag.lightrag.env"
          test -r "$SERVER_ENV_DIR/nimbusrag.worker.env"
          docker network inspect nimbus_default >/dev/null
          if ! docker inspect --format '{{.State.Running}}' nimbus-rag-ollama | grep -qx true; then
            echo "Ollama is not running. Install it separately with: docker compose -f docker-compose.ollama.yml up -d" >&2
            exit 1
          fi
          if ! docker exec nimbus-rag-ollama ollama list | grep -q '^bge-m3:'; then
            echo "The bge-m3 embedding model is missing from Ollama. Install it with docker-compose.ollama.yml first." >&2
            exit 1
          fi
        '''
      }
    }

    stage('Build and deploy LightRAG and worker') {
      steps {
        sh '''
          LIGHTRAG_ENV_FILE="$SERVER_ENV_DIR/nimbusrag.lightrag.env" \
          WORKER_ENV_FILE="$SERVER_ENV_DIR/nimbusrag.worker.env" \
          docker compose -f docker-compose.yml up -d --build
        '''
      }
    }

    stage('Deployment status') {
      steps {
        sh '''
          LIGHTRAG_ENV_FILE="$SERVER_ENV_DIR/nimbusrag.lightrag.env" \
          WORKER_ENV_FILE="$SERVER_ENV_DIR/nimbusrag.worker.env" \
          docker compose -f docker-compose.yml ps
        '''
      }
    }
  }
}
