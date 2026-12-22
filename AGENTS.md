# infrastructure

## Resumo

Cria e configura os ambientes onde os serviços rodam: a nuvem de produção (GCP) e o ambiente local com Docker Compose. Cuida da entrada de tráfego, filas, bancos de dados, segredos, deploys e observabilidade. Não tem regra de negócio.

Arquitetura **planejada**: o repositório ainda está vazio. As ferramentas já estão escolhidas, mas os arquivos de Terraform, Kubernetes e CI/CD serão feitos por último. A visão global está no [AGENTS.md do mcp](https://github.com/TicoSmartSolutions/mcp/blob/main/AGENTS.md).

## Ferramentas

| Item | Escolha |
|---|---|
| Infraestrutura como código | **Terraform**, com o estado guardado num bucket do GCS |
| Onde rodam os serviços | **GKE** (Kubernetes gerenciado do GCP) |
| Redis | **Memorystore for Redis** (gerenciado pelo GCP) |
| Hospedagem do `frontend-web` | **Firebase Hosting**, com CDN e HTTPS |
| CI/CD | **GitHub Actions**: testes e build a cada pull request; deploy no GKE e no Firebase Hosting a cada merge na `main` |

## Ambiente local (Docker Compose)

A primeira entrega roda a arquitetura completa na máquina, para simular produção. O arquivo fica em `local/docker-compose.yml` e espera os repositórios clonados lado a lado na mesma pasta.

O que sobe:

- Todos os serviços, cada um com o seu `Dockerfile`. O `fetch-strategies` sobe um container por grupo de UFs, e o `payment-strategies` separa `checkout` e `settlement-worker`, como em produção.
- RabbitMQ (com o plugin de mensagens com atraso), PostgreSQL, MongoDB e Redis, em imagens oficiais.
- Firebase Emulator Suite (Firestore), só para os avisos em tempo real e os tokens de push do `frontend-web`, que não têm equivalente no MongoDB.
- Emulador do BigQuery (`bigquery-emulator`), alimentado por um consumidor que lê todas as exchanges do RabbitMQ e grava os eventos, para o backoffice ter a linha do tempo e a conciliação.
- Uma pasta local, montada nos containers, no lugar do bucket do GCS.
- Um script inicial que cria os schemas do PostgreSQL, as exchanges e filas do RabbitMQ e as configurações padrão no MongoDB.
- OpenTelemetry Collector e um visualizador de traces (ex.: Jaeger).
- Provedores falsos (Provedor A em JSON e Provedor B em XML) que podem simular demora ou indisponibilidade por configuração.

Os serviços escolhem os Adapters pelas variáveis `MESSAGE_BROKER=rabbitmq`, `DOCUMENT_STORE=mongodb`, `FILE_STORAGE=local` e `PUSH_SENDER=log`. O código é o mesmo de produção.

Equivalência entre produção e o ambiente local:

| Produção (GCP) | Local (Docker Compose) |
|---|---|
| Tópico do Pub/Sub | Exchange `topic` do RabbitMQ com o mesmo nome |
| Assinatura | Fila ligada à exchange |
| Filtro pelo atributo `uf` | Routing key com a UF (ex.: `debts.search.requested.sp`) |
| DLQ | Dead-letter exchange |
| Ordering key por protocolo | Exchange por hash do protocolo (consistent hash), com um consumidor ativo por fila |
| Cloud Tasks | Mensagem com atraso (plugin `delayed message exchange`) |
| Firestore | MongoDB, com índice TTL no lugar da política de TTL |
| Firestore em tempo real (avisos e tokens de push do `frontend-web`) | Emulador do Firestore |
| Firebase Cloud Messaging (push) | Adapter do `PushSender` que só registra o aviso no log |
| GCS | Pasta local montada nos containers |
| Firebase Hosting | Servidor de desenvolvimento do Vite |
| Exportação para o BigQuery | Consumidor que grava os eventos no emulador do BigQuery |
| Secret Manager | Arquivo `.env`, fora do Git, com um `.env.example` versionado |
| Load Balancer + Cloud Armor | Acesso direto ao `api-gateway`, que mantém o rate limit no Redis |
| PostgreSQL e Redis gerenciados | Containers com volume local |
| Coleta de traces, logs e métricas | OpenTelemetry Collector e Jaeger |

## O que cria em produção

| Recurso | Para que serve |
|---|---|
| Load Balancer + Cloud Armor | Distribui o tráfego para o `api-gateway` e bloqueia ataques antes de chegarem aos serviços. |
| Pub/Sub | Tópicos e assinaturas da [tabela de eventos](https://github.com/TicoSmartSolutions/mcp/blob/main/AGENTS.md#filas-e-eventos). Cada assinatura tem DLQ (fila de mensagens com erro). |
| Assinaturas por UF | `debts.search.requested`, `bills.requested` e `vehicle.service.requested` filtradas pelo atributo `uf`, uma por UF. |
| Ordering key | Ativada na assinatura de `settlement.requested`, para liquidar um item por vez em cada protocolo. |
| Exportação para o BigQuery | Assinatura que grava todos os eventos no BigQuery. |
| Cloud Tasks | Filas de entrega agendada para os reagendamentos longos da `payments-api`. |
| PostgreSQL | Um schema por API e réplica de leitura para o backoffice. |
| Firestore | Caminhos das respostas brutas, logs de negócio, feature flags, configurações (inclusive as listas internas de bloqueio do antifraude), inscrições de push e avisos em tempo real do `frontend-web`, com regras de segurança que deixam cada usuário ler só os seus avisos. |
| Cloud Storage (GCS) | Bucket das respostas brutas (JSON), com regra de ciclo de vida para apagar os arquivos vencidos, e bucket do estado do Terraform. |
| Memorystore for Redis | Cache da consulta e contador do rate limit do `api-gateway`. |
| BigQuery | Histórico permanente para análise e conciliação. |
| Secret Manager | Chaves e senhas de todos os serviços e parceiros. |
| GKE | Um deploy por serviço. O `fetch-strategies` tem um deploy por grupo de UFs, e o `payment-strategies` separa `checkout` e `settlement-worker`. Os consumidores de fila escalam pelo tamanho da fila. |
| Firebase Hosting | Arquivos do `frontend-web` (React + PWA). |
| Firebase Cloud Messaging (FCM) | Envio dos avisos por push ao `frontend-web` com o app fechado. |
| Observabilidade | Coleta de traces (OpenTelemetry), logs e métricas, painéis e alertas com metas de nível de serviço (SLO). |

## A validar

- **Autenticação do GitHub Actions no GCP:** proposta de usar Workload Identity Federation, sem chave de conta de serviço guardada no GitHub.
- **Ambientes além de produção** (ex.: homologação): quantos e se ficam no mesmo projeto do GCP.

## Relacionados

- [AGENTS.md do mcp](https://github.com/TicoSmartSolutions/mcp/blob/main/AGENTS.md): visão global, eventos, dados e regras de confiabilidade.
