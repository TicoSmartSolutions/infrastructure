# infrastructure

## Resumo

Sobe o ambiente onde a primeira entrega roda: todos os serviços na máquina, com Docker Compose. Cuida das filas, bancos, provedores simulados e segredos. Não tem regra de negócio.

A nuvem de produção (GCP), a infraestrutura como código e o CI/CD são melhoria futura (ver [Produção](#produção-melhoria-futura)).

Arquitetura **planejada**: o repositório ainda está vazio. A visão global está no [AGENTS.md do mcp](https://github.com/TicoSmartSolutions/mcp/blob/main/AGENTS.md).

## Ambiente local (Docker Compose)

O arquivo fica em `local/docker-compose.yml` e espera os repositórios clonados lado a lado na mesma pasta ou workspace. O passo a passo para rodar está no [README do mcp](https://github.com/TicoSmartSolutions/mcp/blob/main/README.md#como-rodar).

O que sobe:

- Todos os serviços, cada um com o seu `Dockerfile`. O `payment-strategies` separa `checkout` e `settlement-worker`.
- RabbitMQ (com os plugins de mensagem com atraso e de distribuição por hash), PostgreSQL e Redis, em imagens oficiais.
- Um script inicial que cria as exchanges e filas do RabbitMQ. O PostgreSQL sobe vazio: cada API cria o próprio schema, as tabelas e a configuração padrão na subida, pelo SQLAlchemy (sem migrations).
- O serviço de **provedores simulados** (mocks): Provedor A (JSON) e Provedor B (XML) para consulta e boleto, gateways de cartão e PIX, antifraude e bancos liquidantes. Cada um pode simular demora, indisponibilidade e os outros resultados descritos no `AGENTS.md` do [fetch-strategies](https://github.com/TicoSmartSolutions/fetch-strategies/blob/main/AGENTS.md) e do [payment-strategies](https://github.com/TicoSmartSolutions/payment-strategies/blob/main/AGENTS.md), por variáveis no `.env`. Detalhes em [Provedores simulados](#provedores-simulados).

Os serviços escolhem o Adapter das filas pela variável `MESSAGE_BROKER=rabbitmq`, a única implementada na primeira entrega.

Como cada peça é montada no RabbitMQ:

| Peça | Como fica |
|---|---|
| Evento (ex.: `debts.search.requested`) | Exchange do tipo `topic` com o mesmo nome |
| Consumidor | Fila ligada à exchange |
| DLQ (fila de mensagens com erro) | Dead-letter exchange |
| Um item por vez em cada protocolo (`settlement.requested`) | Exchange por hash do protocolo (consistent hash), com um consumidor ativo por fila |
| Entrega agendada (`Scheduler`) | Mensagem com atraso (plugin `delayed message exchange`) |
| Segredos | Arquivo `.env`, fora do Git, com um `.env.example` versionado |

## Provedores simulados

Fazem o papel dos parceiros externos (provedores de consulta, gateways, antifraude e bancos), para rodar o fluxo completo sem contrato nem custo. São o único código de aplicação deste repositório e não têm regra de negócio: só devolvem respostas prontas ou as falhas configuradas.

- **Onde fica:** pasta `mocks/`, com o próprio `Dockerfile`. Feito em Python com FastAPI, a mesma linguagem dos serviços.
- **Como sobe:** um container só, `mock-providers`, na porta `8090`. Fica só na rede interna do Docker Compose (não é aberto para fora, como os parceiros reais não são nossos).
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
| `MOCK_PROVIDER_A_FAILURE` | `none`, `slow`, `unavailable` | Responde normal, demora acima do timeout ou devolve erro 503 |
| `MOCK_PROVIDER_A_DELAY_MS` | Número (ex.: `5000`) | Demora usada no modo `slow` |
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
