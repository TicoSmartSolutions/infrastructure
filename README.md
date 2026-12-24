# infrastructure

Ambiente local da plataforma de débitos veiculares: um `docker compose` sobe a infraestrutura (RabbitMQ, PostgreSQL, Redis), os provedores simulados e todos os serviços, sem passo manual. A descrição das peças e das decisões está no [AGENTS.md](AGENTS.md); os parceiros simulados estão em [mocks/README.md](mocks/README.md).

## Pré-requisitos

- Docker com Compose v2 (testado com Docker Desktop e Compose 5.x) e BuildKit (padrão).
- Os repositórios clonados **lado a lado**, na mesma pasta: o Compose usa os vizinhos como contexto de build.

```text
workspace/
├── api-gateway/
├── debts-search-api/
├── fetch-strategies/
├── fetcher-orchestrator-api/
├── frontend-web/
├── infrastructure/          # este repositório
├── payment-strategies/
├── payments-api/
└── vehicle-debts-common/    # biblioteca comum (contexto nomeado "common")
```

Sem `vehicle-debts-common` ao lado, o build dos serviços Python falha.

## Subir

Na raiz deste repositório:

```bash
cp -n local/.env.example local/.env      # só na primeira vez; os segredos do exemplo são falsos
docker compose -f local/docker-compose.yml up -d --build --wait
```

O `--wait` só termina quando todos os serviços estão saudáveis (cerca de 35 s com as imagens em cache; o primeiro build leva alguns minutos). O PostgreSQL sobe vazio e cada API cria o próprio schema, as tabelas e a configuração padrão na subida; a topologia das filas é importada pelo job `rabbitmq-topology`. Nada mais precisa ser feito.

| O quê | Endereço |
|---|---|
| Frontend | <http://localhost:5173> |
| API pública (`api-gateway`) | <http://localhost:8000> |
| Tokenização do cartão (mock, usada pelo navegador) | <http://localhost:8091> |
| Tela do RabbitMQ (usuário e senha em `local/.env`) | <http://localhost:15672> |

Tudo é publicado apenas em `127.0.0.1`. As APIs internas, os mocks (porta 8090), o PostgreSQL, o Redis e o AMQP ficam só na rede do Compose. Para alcançar PostgreSQL, Redis e AMQP pela máquina (testes de integração), some o override `-f local/docker-compose.host-ports.yml`. Se uma porta do host estiver ocupada, troque a variável `*_HOST_PORT` no `local/.env` (ver comentários no `.env.example`).

Parar e apagar tudo (só deste projeto, `vehicle-debts`):

```bash
docker compose -f local/docker-compose.yml down        # para, mantém os dados
docker compose -f local/docker-compose.yml down -v     # para e apaga os volumes (banco e filas)
```

## Testar os fluxos com `curl`

Datas de referência: o `.env.example` fixa `REFERENCE_DATE=2024-05-10`, então os valores abaixo são os do caso de aceitação (IPVA 1500,00 → 1800,00; MULTA 300,50 → 555,93; `TOTAL` 2355,93, PIX 2238,13).

### Consulta e opções de pagamento

```bash
curl -s -X POST localhost:8000/api/v1/consultas -H 'Content-Type: application/json' \
  -d '{"placa":"ABC1234"}'
```

Devolve 200 com `protocolo`, `debitos`, `resumo` e `pagamentos` (`opcoes`: `TOTAL`, `SOMENTE_IPVA`, `SOMENTE_MULTAS`, com PIX e 1x a 12x). Se a busca demorar, devolve **202** com o `protocolo`: consulte `GET /api/v1/consultas/{protocolo}` até vir 200 (o frontend faz isso a cada 2 s). Se os dois provedores falharem, devolve 502. Qualquer placa válida recebe os mesmos débitos; `ZZZ0000` devolve lista vazia. O resultado fica em cache por 10 minutos.

### Pedido com PIX (confirmação por webhook)

```bash
PROTOCOLO=<protocolo da consulta>
curl -s -X POST localhost:8000/api/v1/pedidos -H 'Content-Type: application/json' \
  -H "Idempotency-Key: $(uuidgen)" \
  -d "{\"protocolo\":\"$PROTOCOLO\",\"opcao\":\"TOTAL\",\"pagamento\":{\"forma\":\"PIX\"}}"
```

Responde 201 com `AGUARDANDO_PAGAMENTO` e o `pix_copia_e_cola`. Cerca de 3 s depois o mock do PIX chama o webhook (assinado, via `api-gateway` → `checkout`), o pedido vai para `EM_LIQUIDACAO` e, item a item, para `LIQUIDADO`:

```bash
curl -s localhost:8000/api/v1/pedidos/<pedido_id>
```

### Pedido com cartão de crédito

```bash
curl -s localhost:8000/api/v1/pagamentos/gateway-cartao            # {"gateway":"card-a"}
curl -s -X POST localhost:8091/card-gateway/card-a/tokens -H 'Content-Type: application/json' \
  -d '{"number":"4111111111111111","holder_name":"Maria Silva","expiry_month":12,"expiry_year":2030,"cvv":"123"}'
curl -s -X POST localhost:8000/api/v1/pedidos -H 'Content-Type: application/json' \
  -H "Idempotency-Key: $(uuidgen)" \
  -d "{\"protocolo\":\"$PROTOCOLO\",\"opcao\":\"SOMENTE_IPVA\",\"pagamento\":{\"forma\":\"CARTAO_CREDITO\",\"parcelas\":6,\"gateway\":\"card-a\",\"token_cartao\":\"<token>\"}}"
```

A aprovação é imediata (`EM_LIQUIDACAO`, parcela de 347,91). Com `MOCK_CARD_A_RESULT=technical_failure`, o pedido volta `AGUARDANDO_PAGAMENTO` com `proximo_gateway: "card-b"`: tokenize o cartão em `card-b` e repita com `POST /api/v1/pedidos/{id}/pagamentos` (mesmo corpo de `pagamento`, novo `Idempotency-Key`). Com `decline`, o pedido fica `RECUSADO`.

> Um débito de uma placa só pode estar em um pedido ativo ou pago (409 `DEBITO_JA_EM_PEDIDO`). Para repetir a demonstração, use outra placa ou apague o banco com `down -v`.

### Simular falhas dos parceiros

Edite os `MOCK_*` no `local/.env` (lista completa no `.env.example`) e recrie só o mock; ele lê os valores a cada requisição:

```bash
# Provedor A fora do ar: a consulta usa o Provedor B (fallback pelo orquestrador).
# Edite MOCK_PROVIDER_A_FAILURE=unavailable no local/.env e recrie o mock:
docker compose -f local/docker-compose.yml up -d mock-providers
```

Também dá para passar a variável só no comando, sem editar o arquivo: `MOCK_PROVIDER_A_FAILURE=slow docker compose -f local/docker-compose.yml up -d mock-providers` (volte ao padrão rodando o mesmo comando sem a variável).

| Cenário | Variável | Resultado observado |
|---|---|---|
| Provedor A indisponível | `MOCK_PROVIDER_A_FAILURE=unavailable` | 200 em menos de 1 s, com dados vindos do Provedor B |
| Provedor A lento | `MOCK_PROVIDER_A_FAILURE=slow` | 3 s de timeout × 2 tentativas, depois fallback para o B: o `POST` devolve 202 após 5 s e o `GET` devolve 200 em cerca de 6,5 s |
| Os dois provedores fora | `MOCK_PROVIDER_{A,B}_FAILURE=unavailable` | 502 `PROVEDORES_INDISPONIVEIS` |
| Cartão A com falha técnica | `MOCK_CARD_A_RESULT=technical_failure` | `proximo_gateway: card-b` |
| Cartão recusado | `MOCK_CARD_A_RESULT=decline` | `RECUSADO` |
| Bancos fechados | `MOCK_BANK_{A,B}_RESULT=out_of_hours` + `MOCK_BANK_{A,B}_REOPEN_SECONDS` | item `LIQUIDANDO`; a liquidação é reagendada (mensagem com `x-opt-delivery-time`) e conclui depois da reabertura |

## Rastrear um fluxo pelo `trace_id`

O `api-gateway` cria um `trace_id` por requisição (ignora o que o cliente mandar), devolve-o no cabeçalho `X-Trace-Id` e o repassa em `traceparent` às APIs e às mensagens. Todos os logs são JSON:

```bash
docker compose -f local/docker-compose.yml logs --no-log-prefix | grep <trace_id>
```

- **Consulta:** `api-gateway`, `debts-search-api`, `payments-api` (opções), `fetch-strategies` e `fetcher-orchestrator-api`.
- **Criação do pedido:** `api-gateway`, `payments-api` e `checkout`.
- **Confirmação do pagamento:** o webhook inicia um trace novo (o gateway de pagamento é quem chama) que segue por `api-gateway`, `checkout`, `payments-api`, `fetch-strategies` (boleto), `fetcher-orchestrator-api` e `settlement-worker` até o pedido ficar `LIQUIDADO`.
- Os mocks (`mock-providers`) não registram o `trace_id`: são parceiros externos simulados.

## Conferir o RabbitMQ

```bash
docker compose -f local/docker-compose.yml exec rabbitmq rabbitmqctl list_queues name messages consumers
```

Em operação normal todas as filas (e as `*.dlq`) ficam com 0 mensagens e 1 consumidor, exceto `payments-api.payments.order.expiry`, que guarda uma mensagem agendada (30 min) por pedido criado, e `payments-api.payments.attempt.reconcile`, que guarda uma (a partir de 60 s) por tentativa de pagamento criada. Mensagem em `*.dlq` indica falha no consumidor (limite de 5 entregas); veja o log do serviço dono. A tela <http://localhost:15672> mostra o mesmo e as taxas por fila.

## Solução de problemas

| Sintoma | Causa e saída |
|---|---|
| `set X in local/.env` ao subir | O `.env` está sem uma variável obrigatória: copie de novo do `.env.example` (`cp -n` não sobrescreve; compare os dois). |
| `port is already allocated` | Outro processo usa a porta no host: troque a `*_HOST_PORT` no `local/.env`. Se mudar a do gateway ou a da tokenização, ajuste também `VITE_API_URL` / `VITE_GATEWAY_SDK_URL` e suba com `--build` (o Vite grava as URLs no bundle). |
| Build falha em `common` | `vehicle-debts-common` não está ao lado deste repositório. |
| 409 ao criar pedido | O débito da placa já está em outro pedido: use outra placa ou `down -v`. |
| 429 | Limite por IP do gateway (`RATE_LIMIT_PER_MINUTE`, 120 por padrão). No Docker Desktop todo o tráfego do navegador pode chegar com o mesmo IP. |
| Frontend chama a URL errada | `VITE_*` são lidas só no build: rode `up -d --build frontend-web`. |
| `TopologyNotFoundError` depois de atualizar o repositório | A topologia só é importada quando o job sobe: rode `docker compose -f local/docker-compose.yml restart rabbitmq-topology`. |
