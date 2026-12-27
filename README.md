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
# só na primeira vez; os segredos do exemplo são falsos
cp -n local/.env.example local/.env
# subir os serviços
docker compose -f local/docker-compose.yml up -d --build --wait
# verificar logs
docker compose -f local/docker-compose.yml logs <serviço> -f
docker compose -f local/docker-compose.yml logs api-gateway debts-search-api fetcher-orchestrator-api fetch-strategies payments-api checkout settlement-worker | grep -F '<protocol_id>'
# consultar bd
docker compose -f local/docker-compose.yml exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT ..."'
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
curl -s -X POST localhost:8000/api/v1/consultas -H 'Content-Type: application/json' -d '{"placa":"ABC1234"}'
```

Uma placa **sem resultado em cache** devolve **202** na hora, sem esperar o provedor, com o `protocolo` e a `mensagem` "Em breve você será notificado quando seus débitos estiverem prontos.". Consulte `GET /api/v1/consultas/{protocolo}` até vir 200 (o frontend faz isso a cada 2 s):

```bash
PROTOCOLO=<protocolo devolvido pelo POST> ou <PLACA>
curl -s localhost:8000/api/v1/consultas/$PROTOCOLO
```

Enquanto a busca não termina, o `GET` devolve 202 com o mesmo `protocolo`. Quando termina, devolve 200 com `protocolo`, `debitos`, `resumo` e `pagamentos` (`opcoes`: `TOTAL`, `SOMENTE_IPVA`, `SOMENTE_MULTAS`, com PIX e 1x a 12x). Com o padrão do mock (sem atraso), isso leva poucos segundos.

Para ver o 202 por mais tempo, deixe o `MOCK_PROVIDER_A_FAILURE=slow` com `MOCK_PROVIDER_A_DELAY_MS=30000` que é o delay do provedor. O Provedor A é **esperado** (até 120 s): o resultado vem dele, em cerca de 30 s, sem chamada ao B.

Se consultar a mesma placa de novo **antes** de a busca terminar, o `POST` devolve 202 com o **mesmo `protocolo`** e a mensagem "Sua consulta já está em andamento. Em breve você será notificado.". Os provedores não são chamados outra vez.

Se quiser ver a troca de provedor caso o primeiro falhe use `MOCK_PROVIDER_A_FAILURE=unavailable` e `MOCK_PROVIDER_B_FAILURE=none`.

Para ver a troca de provedor por **timeout**, deixe o `MOCK_PROVIDER_A_FAILURE=slow` com `MOCK_PROVIDER_A_DELAY_MS=150000`: o Provedor A é esperado por 120 s, o tempo estoura (sem nova tentativa) e a busca segue para o B, que responde na hora. O `GET` devolve 200 com os dados do B em cerca de 2 min. A busca que passar de 300 s termina com erro (502 `PROVEDORES_INDISPONIVEIS`).

Para ver a **notificação**, faça o `POST` com o Provedor A em 30 s (ou 150 s) e **não consulte** o `GET` (é o mesmo que fechar a página). Cerca de 10 s depois de a busca terminar sem ninguém ter lido o resultado, o `debts-search-api` registra um aviso (só em log, sem e-mail nem push, com a placa mascarada), uma vez por busca:

```sh
docker compose -f local/docker-compose.yml logs debts-search-api | grep search_notification
```

Se alguém ler o resultado antes disso (pelo `GET` por protocolo ou por uma nova consulta da placa), não há aviso.

A **busca por protocolo** vale a qualquer momento: `GET /api/v1/consultas/{protocolo}` devolve o resultado concluído mesmo depois do cache da placa expirar (na tela inicial há um campo para o protocolo). Só o pagamento tem limite: 30 min depois da resposta do provedor.

Se os dois provedores falharem, devolve **502**. Para ver a falha, deixe A e B fora com `MOCK_PROVIDER_A_FAILURE=unavailable` e `MOCK_PROVIDER_B_FAILURE=unavailable`.

Qualquer placa válida recebe os mesmos débitos; `ZZZ0000` devolve lista vazia. O resultado fica em cache por 25 minutos: nesse prazo, uma nova consulta da mesma placa devolve 200 na hora. Para repetir os cenários de demora ou de notificação com a mesma placa, use outra placa ou espere o cache expirar.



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

Para validar a mudança de provedor devido a `MOCK_PIX_A_RESULT=technical_failure` pode executar o log abaixo:

```sh
docker compose -f local/docker-compose.yml logs checkout | grep -E "trying the next one|checkout finished"

docker compose -f local/docker-compose.yml exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT o.plate, a.gateway, a.status, a.created_at FROM payments.payment_attempts a JOIN payments.orders o ON o.id = a.order_id ORDER BY a.created_at DESC LIMIT 5;"'
```

### Pedido com cartão de crédito

```bash
curl -s localhost:8000/api/v1/pagamentos/gateway-cartao            # {"gateway":"card-a"}
curl -s -X POST localhost:8091/card-gateway/card-a/tokens -H 'Content-Type: application/json' \
  -d '{"number":"5395284776171862","holder_name":"Maria Silva","expiry_month":12,"expiry_year":2030,"cvv":"123"}'
curl -s -X POST localhost:8000/api/v1/pedidos -H 'Content-Type: application/json' \
  -H "Idempotency-Key: $(uuidgen)" \
  -d "{\"protocolo\":\"$PROTOCOLO\",\"opcao\":\"SOMENTE_IPVA\",\"pagamento\":{\"forma\":\"CARTAO_CREDITO\",\"parcelas\":6,\"gateway\":\"card-a\",\"token_cartao\":\"<token>\"}}"
```

A aprovação é imediata (`EM_LIQUIDACAO`, parcela de 347,91). Com `MOCK_CARD_A_RESULT=technical_failure`, o pedido volta `AGUARDANDO_PAGAMENTO` com `proximo_gateway: "card-b"`: tokenize o cartão em `card-b` e repita com `POST /api/v1/pedidos/{id}/pagamentos` (mesmo corpo de `pagamento`, novo `Idempotency-Key`). Com `decline`, o pedido fica `RECUSADO`.

Para simular um chargeback coloque o `MOCK_CARD_A_RESULT=approve` e `MOCK_CARD_A_CHARGEBACK=true` e faz a consulta normal e pague com o cartão. O chargeback não aparece na tela nem muda o status do pedido. Cerca de 3s depois da aprovação ele só preenche `chargeback_at` e gera um log, e a liquidação segue normalmente, podemos ver as evidencias nos comandos abaixo:

```sh
docker compose -f local/docker-compose.yml logs payments-api | grep chargeback_received

docker compose -f local/docker-compose.yml exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT plate, status, chargeback_at FROM payments.orders WHERE chargeback_at IS NOT NULL;"'
```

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
| Provedor A lento | `MOCK_PROVIDER_A_FAILURE=slow` com `MOCK_PROVIDER_A_DELAY_MS=30000` | O `POST` devolve 202 na hora, o A é esperado e o `GET` devolve 200 em cerca de 30 s, com dados do A (sem chamada ao B) |
| Provedor A lento além do limite | `MOCK_PROVIDER_A_FAILURE=slow` com `MOCK_PROVIDER_A_DELAY_MS=150000` | O A é esperado por 120 s (timeout sem nova tentativa) e a busca cai para o B: o `GET` devolve 200 em cerca de 2 min, com dados do B |
| Resultado não lido | Qualquer busca lenta, sem fazer o `GET` | Cerca de 10 s depois de a busca terminar, o log `search_notification` aparece uma vez no `debts-search-api` |
| Os dois provedores fora | `MOCK_PROVIDER_{A,B}_FAILURE=unavailable` | 502 `PROVEDORES_INDISPONIVEIS` |
| Cartão A com falha técnica | `MOCK_CARD_A_RESULT=technical_failure` | `proximo_gateway: card-b` |
| Cartão recusado | `MOCK_CARD_A_RESULT=decline` | `RECUSADO` |
| Bancos fechados | `MOCK_BANK_{A,B}_RESULT=out_of_hours` + `MOCK_BANK_{A,B}_REOPEN_SECONDS` | item `LIQUIDANDO`; a liquidação é reagendada (mensagem com `x-opt-delivery-time`) e conclui depois da reabertura |

## Simulação antifraud

|Primário|Secundário|Resultado da compra|`outcome` no log|
|--------|----------|-------------------|----------------|
|`approve`|não é consultado|segue para a cobrança no cartão|`APPROVED`|
|`deny`|não é consultado|recusada|`DENIED`|
|`review`|`approve`|segue para a cobrança no cartão|`APPROVED`|
|`review`|`deny`|recusada|`DENIED`|
|`review`|`review`|recusada, porque ninguém resolveu a revisão, futuramente vai para o backoffice para revisão manual|`REVIEW_REFUSED`|

Quando a compra é recusada:
- O cartão não é cobrado e o `card-b` não é tentado.
- O pedido vira `RECUSADO`, com o motivo "O pagamento não foi aprovado pela análise de segurança".
- Os débitos são liberados para um novo pedido.

Se o primário falhar tecnicamente (timeout ou fora do ar), o secundário também não é chamado. A compra é recusada com `antifraud_unavailable`. O mock não tem um valor para simular essa falha no antifraude, só `approve`, `deny` e `review`.

Logs:
```sh
docker compose -f local/docker-compose.yml logs checkout | grep "antifraud evaluated"
```

## Rastrear um fluxo pelo `trace_id`

Cada jornada (da consulta ao pagamento) tem **um `trace_id`**, usado pelos desenvolvedores para depurar o fluxo. O usuário final enxerga só o **`protocolo`** (`protocol_id`), o identificador dele. Os dois são valores independentes (um não é calculado a partir do outro) e ficam ligados:

- **Nos logs:** as linhas trazem `trace_id` e `protocol_id`, então se filtra por qualquer um. Todos os logs são JSON:

  ```bash
  docker compose -f local/docker-compose.yml logs --no-log-prefix | grep <trace_id>
  docker compose -f local/docker-compose.yml logs --no-log-prefix | grep <protocol_id>
  ```

- **No banco:** a tabela `search.protocols` tem `id` (o protocolo) e `trace_id`.

  ```bash
  docker compose -f local/docker-compose.yml exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT id, trace_id FROM search.protocols ORDER BY created_at DESC LIMIT 5;"'
  ```

- **Ids provisórios:** o `api-gateway` ignora o `traceparent` que o cliente mandar e cria o `trace_id` da requisição que abre a jornada. Nas requisições seguintes (acompanhamento, pedido, webhook) ele só conhece a jornada depois da resposta; a linha de chegada leva um `trace_id` provisório, e as linhas seguintes trazem `request_trace_id` ligando o provisório ao da jornada.

- **Consulta:** `api-gateway`, `debts-search-api`, `payments-api` (opções), `fetch-strategies` e `fetcher-orchestrator-api`.
- **Criação do pedido:** `api-gateway`, `payments-api` e `checkout`.
- **Confirmação do pagamento:** o gateway de pagamento devolve no webhook o `external_reference` (`<protocol_id>:<trace_id>`) que a cobrança enviou. O webhook volta à jornada original (webhook sem `external_reference` continua válido, mas fica sob um trace próprio) e segue por `api-gateway`, `checkout`, `payments-api`, `fetch-strategies` (boleto), `fetcher-orchestrator-api` e `settlement-worker` até o pedido ficar `LIQUIDADO`.
- Os mocks (`mock-providers`) não registram o `trace_id`: são parceiros externos simulados. Os mocks de PIX e cartão só guardam o `external_reference` da cobrança e o devolvem no webhook; os de boleto recebem o valor atualizado (`updated_amount` / `<updated_value>`) e emitem o boleto nele.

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
| Erro de coluna ausente ou valores antigos (prazo de 30 s, cache de 10 min) no `debts-search-api` | O banco local é de antes da consulta assíncrona: recrie com `docker compose -f local/docker-compose.yml down -v` (apaga os dados locais). |
