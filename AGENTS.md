# infrastructure

## Resumo

Sobe o ambiente onde a primeira entrega roda: todos os serviços na máquina, com Docker Compose. Cuida das filas, bancos, provedores simulados e segredos. Não tem regra de negócio.

A nuvem de produção (GCP), a infraestrutura como código e o CI/CD são melhoria futura (ver [Produção](#produção-melhoria-futura)).

Arquitetura **implementada**: `local/docker-compose.yml` sobe a infraestrutura (RabbitMQ, PostgreSQL, Redis, topologia das filas), os provedores simulados e todos os serviços da aplicação, com um comando. O passo a passo, os testes manuais dos fluxos e a solução de problemas estão no [README](README.md). A visão global está no [AGENTS.md do mcp](https://github.com/TicoSmartSolutions/mcp/blob/main/AGENTS.md).

## Ambiente local (Docker Compose)

O arquivo fica em `local/docker-compose.yml` e espera os repositórios clonados lado a lado na mesma pasta ou workspace (os `build.context` e `additional_contexts` apontam para `../../<repositório>`, a partir de `local/`). O passo a passo para rodar está no [README](README.md) e no [README do mcp](https://github.com/TicoSmartSolutions/mcp/blob/main/README.md#como-rodar).

O que sobe (projeto Compose `vehicle-debts`):

| Serviço | Origem | Porta | Publicada | Espera (`depends_on`, `service_healthy`) |
|---|---|---|---|---|
| `rabbitmq`, `postgres`, `redis` | imagens oficiais | 5672/15672, 5432, 6379 | só a tela do RabbitMQ (15672) | — |
| `rabbitmq-topology` | imagem do RabbitMQ (job) | — | não | `rabbitmq` |
| `mock-providers` | `infrastructure/mocks` | 8090 / 8091 | só a 8091 | — |
| `fetcher-orchestrator-api` | repositório de mesmo nome | 8003 | não | topologia, `postgres` |
| `debts-search-api` | repositório de mesmo nome | 8001 | não | topologia, `postgres`, `redis` |
| `checkout` | `payment-strategies` (comando padrão) | 8004 | não | topologia, `mock-providers` |
| `settlement-worker` | `payment-strategies` (mesma imagem, `python -m apps.settlement_worker.main`) | — | não | topologia, `checkout`, `mock-providers` |
| `payments-api` | repositório de mesmo nome | 8002 | não | topologia, `postgres`, `debts-search-api`, `checkout` |
| `fetch-strategies` | repositório de mesmo nome (`python -m worker`) | — | não | topologia, `fetcher-orchestrator-api`, `mock-providers` |
| `api-gateway` | repositório de mesmo nome | 8000 | `127.0.0.1` | `redis`, `debts-search-api`, `payments-api`, `checkout` |
| `frontend-web` | repositório de mesmo nome | 5173 | `127.0.0.1` | — |

- Cada serviço tem o seu `Dockerfile`; todos os de Python recebem a biblioteca comum como contexto nomeado (`additional_contexts: {common: ../../vehicle-debts-common}`). O `checkout` e o `settlement-worker` usam a **mesma imagem** (`vehicle-debts/payment-strategies:local`, construída pelo `checkout`). O `frontend-web` recebe `VITE_API_URL` e `VITE_GATEWAY_SDK_URL` como `build.args`, porque o Vite as grava no bundle na construção.
- Healthchecks: os `Dockerfile` trazem o das APIs, do gateway, dos mocks e do frontend; o do `checkout` (a imagem é compartilhada com o worker) fica no compose. `fetch-strategies` e `settlement-worker` não têm porta HTTP, então não têm healthcheck: `restart: unless-stopped` os reinicia e `--wait` espera só o estado *running*.
- RabbitMQ 4.4 (imagem `rabbitmq:4.4-management`, com o plugin de distribuição por hash `rabbitmq_consistent_hash_exchange`), PostgreSQL e Redis, em imagens oficiais, cada um com healthcheck. **Não há plugin de mensagem com atraso** (o `rabbitmq_delayed_message_exchange` foi arquivado e não carrega no RabbitMQ 4.3 em diante): a entrega agendada é nativa do RabbitMQ 4.4 (ver [Entrega agendada](#entrega-agendada)).
- Um job inicial, `rabbitmq-topology`, que importa o arquivo `local/rabbitmq/definitions.json` (exchanges, filas, DLX, DLQs e ligações) pela API de gerenciamento. É idempotente: roda a cada subida e repetir a importação não muda nada. Os serviços que usam filas dependem dele (`depends_on: rabbitmq-topology` com `condition: service_healthy`). O PostgreSQL sobe vazio: cada API cria o próprio schema, as tabelas e a configuração padrão na subida, pelo SQLAlchemy (sem migrations), então um ambiente novo funciona sem passo manual.
- O serviço de **provedores simulados** (mocks): Provedor A (JSON) e Provedor B (XML) para consulta e boleto, gateways de cartão e PIX, antifraude e bancos liquidantes. Cada um pode simular demora, indisponibilidade e os outros resultados descritos no `AGENTS.md` do [fetch-strategies](https://github.com/TicoSmartSolutions/fetch-strategies/blob/main/AGENTS.md) e do [payment-strategies](https://github.com/TicoSmartSolutions/payment-strategies/blob/main/AGENTS.md), por variáveis no `.env`. Detalhes em [Provedores simulados](#provedores-simulados).
- Os valores de `local/.env` são passados de forma explícita a cada serviço (`environment:` com interpolação), não por `env_file`: cada container recebe só o que usa, e as variáveis `MOCK_*` ausentes no `.env` caem no padrão do compose.
- Tudo é rastreável por um `trace_id` **por jornada** (da consulta ao pagamento), diferente do protocolo (`protocol_id`, o identificador do usuário final); as linhas de log trazem os dois e `search.protocols` tem `id` e `trace_id`. Ele aparece nos logs de todos os serviços que participam do fluxo (inclusive os que consomem mensagens, pelo header `traceparent`). A cobrança envia ao gateway de pagamento o `external_reference` (`<protocol_id>:<trace_id>`), que os mocks guardam e devolvem no webhook (campo opcional). Os mocks de boleto exigem o valor atualizado do débito (`updated_amount` no Provedor A, `<updated_value>` no B) e emitem nesse valor. Ver [Rastrear um fluxo](README.md#rastrear-um-fluxo-pelo-trace_id).

Os serviços escolhem o Adapter das filas pela variável `MESSAGE_BROKER=rabbitmq`, a única implementada na primeira entrega.

Como cada peça é montada no RabbitMQ:

| Peça | Como fica |
|---|---|
| Evento (ex.: `debts.search.requested`) | Exchange do tipo `topic` com o mesmo nome |
| Consumidor | Fila `quorum` chamada `<consumidor>.<exchange>`, ligada à exchange com `#`, com `x-delivery-limit` 5 |
| DLQ (fila de mensagens com erro) | Dead-letter exchange `dlx` (tipo `direct`); cada fila manda para `<fila>.dlq`, uma fila `quorum` ligada ao `dlx` com a chave igual ao nome da fila |
| Um item por vez em cada protocolo (`settlement.requested`) | `topic` → exchange `settlement.requested.hash` (`x-consistent-hash`, ligação entre exchanges) → 4 filas, cada uma com `x-single-active-consumer` |
| Entrega agendada (`Scheduler`) | Header `x-opt-delivery-time` na mensagem (ver [Entrega agendada](#entrega-agendada)) |
| Segredos | Arquivo `.env`, fora do Git, com um `.env.example` versionado |

Exchanges, filas e consumidores criados (tudo em `local/rabbitmq/definitions.json`):

| Exchange (`topic`) | Fila (consumidor) |
|---|---|
| `debts.search.requested` | `fetch-strategies.debts.search.requested` |
| `debts.search.completed` | `debts-search-api.debts.search.completed` |
| `bills.requested` | `fetch-strategies.bills.requested` |
| `bills.completed` | `payments-api.bills.completed` |
| `settlement.requested` | via `settlement.requested.hash`: `payment-strategies.settlement.requested.0` a `.3` |
| `settlement.completed` | `payments-api.settlement.completed` |
| `payment.status_changed` | `payments-api.payment.status_changed` |
| `fetcher.results` | `fetcher-orchestrator-api.fetcher.results` |
| `payments.item.retry` (interna, agendada) | `payments-api.payments.item.retry` |
| `payments.order.expiry` (interna, agendada) | `payments-api.payments.order.expiry` |
| `payments.attempt.reconcile` (interna, agendada) | `payments-api.payments.attempt.reconcile` |

Cada fila acima tem a sua `<fila>.dlq`. Adicionar um evento ou consumidor é incluir exchange, fila, DLQ e ligações no `definitions.json`.

Regras para quem consome (vale para o Adapter do `MessageBus`):

- Para devolver uma mensagem à fila e contar no `delivery-limit`, use `basic.reject` com `requeue=true`. O `basic.nack` com `requeue=true` **não conta** no limite e pode repetir a mensagem para sempre. Para mandar direto à DLQ, `reject` ou `nack` com `requeue=false`.
- Filas com `x-single-active-consumer` não aceitam `basic.get`: só consumidor.
- A chave de roteamento é o `protocol_id`; é ela que o hash usa para escolher a fila.

### Entrega agendada

O plugin `delayed message exchange` foi arquivado e não carrega no RabbitMQ 4.3 em diante, então não é usado. No RabbitMQ 4.4 qualquer fila `quorum` aceita mensagem com atraso, sem plugin, tipo de exchange nem argumento de fila:

- O `Scheduler` publica na exchange normal, com o header `x-opt-delivery-time` (inteiro `long`, instante **absoluto** em milissegundos Unix). A fila guarda a mensagem na hora e só a entrega ao consumidor depois desse instante.
- Vale para as filas `payments-api.payments.item.retry`, `payments-api.payments.order.expiry` e `payments-api.payments.attempt.reconcile`, entre outras. A mensagem agendada conta no limite de tamanho da fila e aparece na coluna *Delayed* da tela de gerenciamento.
- Verificado neste ambiente (RabbitMQ 4.4, publicação AMQP 0-9-1 pelo `aio-pika`): mensagem com `x-opt-delivery-time` 10 s à frente foi entregue aos 10,0 s; a sem header, na hora.
- Alternativa, caso uma versão futura mude isso: fila de espera com `x-message-ttl` e dead-letter para a fila de trabalho (TTL por fila, não por mensagem).

### Portas

| Item | Porta | Publicada |
|---|---|---|
| `api-gateway` | 8000 | `127.0.0.1` (`GATEWAY_HOST_PORT`) |
| `frontend-web` | 5173 | `127.0.0.1` (`FRONTEND_HOST_PORT`) |
| RabbitMQ, tela de gerenciamento | 15672 | `127.0.0.1` (`RABBITMQ_MANAGEMENT_HOST_PORT`) |
| `mock-providers` (só tokenização do cartão) | 8091 | `127.0.0.1` (`MOCK_TOKENIZATION_HOST_PORT`) |
| `mock-providers` (demais parceiros) | 8090 | não (só rede interna do Compose) |
| `debts-search-api`, `payments-api`, `fetcher-orchestrator-api`, `checkout` | 8001, 8002, 8003, 8004 | não (só rede interna) |
| RabbitMQ (AMQP), PostgreSQL e Redis | 5672, 5432, 6379 | não; só com o override opcional `local/docker-compose.host-ports.yml`, também em `127.0.0.1` (portas configuráveis no `.env`) |

O override serve para desenvolver fora do Docker e para testes de integração: `docker compose -f local/docker-compose.yml -f local/docker-compose.host-ports.yml up -d --wait`. Se uma porta já estiver em uso na máquina, troque a variável `*_HOST_PORT` correspondente no `local/.env` (e, para o gateway e a tokenização, também `VITE_API_URL` e `VITE_GATEWAY_SDK_URL`, que o navegador usa; para o frontend, `FRONTEND_ORIGIN`).

O limite de requisições por IP do `api-gateway` conta o IP do socket (o `X-Forwarded-For` nunca é confiado). No Docker Desktop o tráfego do navegador costuma chegar ao container com o IP da ponte do Docker, então na prática o limite vale para a máquina inteira (suficiente para uso local: o polling do frontend usa cerca de 30 requisições por minuto). Se precisar de mais, aumente `RATE_LIMIT_PER_MINUTE` no `.env`.

## Provedores simulados

Fazem o papel dos parceiros externos (provedores de consulta, gateways, antifraude e bancos), para rodar o fluxo completo sem contrato nem custo. São o único código de aplicação deste repositório e não têm regra de negócio: só devolvem respostas prontas ou as falhas configuradas.

- **Onde fica:** pasta `mocks/`, com o próprio `Dockerfile`. Feito em Python com FastAPI, a mesma linguagem dos serviços.
- **Como sobe:** um container só, `mock-providers`, na porta `8090`. Fica só na rede interna do Docker Compose (não é aberto para fora, como os parceiros reais não são nossos). A exceção é a **tokenização do cartão**: o frontend tokeniza direto no gateway, então um app só dessa rota, no mesmo container, escuta na porta `8091`, publicada apenas em `127.0.0.1`. O resto segue na `8090`, interno.
- **Quem chama:** o `fetch-strategies` (Provedor A e Provedor B) e o `payment-strategies` (gateways, antifraude e bancos), sempre por HTTP. Assim o timeout e a indisponibilidade acontecem de verdade, pela rede.
- **Dados:** os débitos devolvidos ficam em arquivos de exemplo em `mocks/data/`, com os dados do [task.pdf](https://github.com/TicoSmartSolutions/mcp/blob/main/docs/task.pdf). Os dois provedores devolvem os mesmos débitos, cada um no seu formato.

Cada parceiro tem um prefixo de rota próprio:

| Parceiro | Prefixo | Formato |
|---|---|---|
| Provedor A (consulta e boleto) | `/provider-a` | JSON |
| Provedor B (consulta e boleto) | `/provider-b` | XML |
| Gateway de cartão | `/card-gateway` | JSON |
| Gateway de PIX | `/pix-gateway` | JSON |
| Antifraude | `/antifraud` | JSON |
| Bancos liquidantes | `/banks/{banco}` | JSON |

O comportamento de cada parceiro é escolhido no `.env`, com o padrão `MOCK_<PARCEIRO>_<O_QUE>`. Sem variável, o parceiro responde com sucesso. Exemplos:

| Variável | Valores | Efeito |
|---|---|---|
| `MOCK_PROVIDER_A_FAILURE` | `none`, `slow`, `unavailable` | Responde normal, demora `MOCK_PROVIDER_A_DELAY_MS` ou devolve erro 503 |
| `MOCK_PROVIDER_A_DELAY_MS` | Número (ex.: `5000`) | Demora usada no modo `slow`. Na consulta de débitos o provedor é esperado por até 120 s: com `30000` a resposta vem do mesmo provedor; só acima de `120000` (ex.: `150000`) há timeout e troca de provedor |
| `MOCK_PROVIDER_A_BILL_RESULT` | `ok`, `amount_changed`, `already_paid` | Boleto normal, débito que mudou de valor ou que já foi pago |
| `MOCK_PROVIDER_B_*` | Os mesmos do Provedor A | Idem, para o Provedor B |

As variáveis dos gateways, do antifraude e dos bancos seguem o mesmo padrão, com os resultados da tabela "Simulação dos parceiros" do [payment-strategies](https://github.com/TicoSmartSolutions/payment-strategies/blob/main/AGENTS.md). A lista completa fica no `local/.env.example`.

## Produção (melhoria futura)

As ferramentas já escolhidas para quando o projeto for para a nuvem:

| Item | Escolha |
|---|---|
| Infraestrutura como código | **Terraform** no GCP, com o estado guardado num bucket do GCS |
| Onde rodam os serviços | **GKE** (Kubernetes gerenciado do GCP), um deploy por serviço, escalando pelo tamanho da fila |
| Filas e entrega agendada | **Pub/Sub** e **Cloud Tasks**, com novos Adapters de `MessageBus` e `Scheduler` |
| Entrada de tráfego | **Load Balancer** com **Cloud Armor** para segurança contra ataques. |
| Bancos | PostgreSQL gerenciado, Firestore, BigQuery e **Memorystore for Redis** |
| Segredos | **Secret Manager** |
| Hospedagem do `frontend-web` | **Firebase Hosting**, com CDN e HTTPS |
| CI/CD | **GitHub Actions**: testes e build a cada pull request; deploy no GKE e no Firebase Hosting a cada merge na `main`, com autenticação no GCP por Workload Identity Federation |

A lista completa está em [Melhorias futuras](https://github.com/TicoSmartSolutions/mcp/blob/main/README.md#melhorias-futuras).

## A validar

Nenhum ponto em aberto no momento.

## Relacionados

- [AGENTS.md do mcp](https://github.com/TicoSmartSolutions/mcp/blob/main/AGENTS.md): visão global, eventos, dados e regras de confiabilidade.
- [README do mcp](https://github.com/TicoSmartSolutions/mcp/blob/main/README.md): como rodar e melhorias futuras.
