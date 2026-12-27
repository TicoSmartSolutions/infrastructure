# Provedores simulados (`mocks/`)

Serviço FastAPI que faz o papel dos parceiros externos: provedores de débitos (A e B), gateways de cartão e PIX, antifraude e bancos liquidantes. Não tem regra de negócio e não depende da biblioteca comum. O container roda **dois apps no mesmo processo** (`python -m app.serve`):

| Porta | App | Publicada |
|---|---|---|
| `8090` | Todos os parceiros, menos a tokenização de cartão | Só na rede interna do Docker Compose |
| `8091` | Só `POST /card-gateway/{gateway}/tokens`, com CORS para `FRONTEND_ORIGIN` | Em `127.0.0.1`, para o navegador |

Os débitos vêm de `data/debts.json` (dados do `task.pdf`). Idempotência, tokens e pagamentos ficam só em memória: reiniciar o container esquece tudo.

## Como rodar

```bash
docker build mocks/ -t mock-providers
docker run --rm -p 127.0.0.1:8090:8090 -p 127.0.0.1:8091:8091 mock-providers

# Sem Docker
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/python -m app.serve
```

## Estrutura

| Arquivo | Responsabilidade |
|---|---|
| `app/serve.py` | Sobe os dois apps (8090 e 8091) no mesmo processo. |
| `app/main.py` | App da 8090: inclui um router por parceiro, valida as variáveis na subida e expõe `GET /health`. |
| `app/tokenization.py` | App da 8091: só a tokenização, CORS, limite de 16 KB e erro sem eco do dado enviado. |
| `app/card_tokens.py` | Tokens emitidos e o gateway que emitiu cada um (nunca guarda dado de cartão). |
| `app/provider_a.py`, `app/provider_b.py` | Rotas do Provedor A (JSON) e do B (XML). Só traduzem o formato. |
| `app/card_gateway.py`, `app/pix_gateway.py` | Cobranças dos gateways `card-a`/`card-b` e `pix-a`/`pix-b`. |
| `app/antifraud.py`, `app/banks.py` | Antifraude `primary`/`secondary` e bancos `bank-a`/`bank-b`. |
| `app/webhooks.py` | Envio assinado e com tentativas dos webhooks (PIX pago e chargeback). |
| `app/idempotency.py`, `app/partners.py` | Memória de chaves de idempotência (limitada) e peças comuns (valor, hora, id do parceiro). |
| `app/bills.py` | Decisão do boleto, igual para os dois provedores. |
| `app/behavior.py`, `app/env_config.py` | Variáveis `MOCK_*` dos provedores (demora, indisponibilidade) e leitura/validação comum das variáveis. |
| `app/debts_data.py`, `app/plates.py`, `app/errors.py` | Débitos de exemplo, validação de placa e corpo de erro. |

Para um novo parceiro: criar o módulo com um `APIRouter` (prefixo próprio) e incluí-lo em `create_app()`.

## Variáveis de ambiente

`X` é `A` ou `B`. Variável ausente ou vazia usa o padrão. Valor inválido derruba o app na subida. As variáveis são lidas a cada chamada.

| Variável | Valores | Padrão | Efeito |
|---|---|---|---|
| `MOCK_PROVIDER_X_FAILURE` | `none`, `slow`, `unavailable` | `none` | `slow` espera `DELAY_MS` e responde normal. `unavailable` responde `503`. Vale para as duas rotas do provedor. |
| `MOCK_PROVIDER_X_DELAY_MS` | inteiro de `0` a `300000` | `5000` | Demora usada no modo `slow`. |
| `MOCK_PROVIDER_X_BILL_RESULT` | `ok`, `amount_changed`, `already_paid` | `ok` | Resultado do boleto (ver abaixo). |
| `MOCK_DATA_DIR` | caminho | `data/` do projeto | Pasta do `debts.json`. |
| `MOCK_CARD_X_RESULT` | `approve`, `decline`, `technical_failure`, `slow` | `approve` | Resultado da cobrança no cartão (ver abaixo). |
| `MOCK_CARD_X_CHARGEBACK` | `true`, `false` | `false` | Com `true`, toda cobrança **aprovada** gera um webhook `CHARGEBACK` 3 s depois. |
| `MOCK_CARD_X_DELAY_MS` | inteiro de `0` a `300000` | `5000` | Opcional (não está no `.env.example`). Demora do modo `slow`. |
| `MOCK_PIX_X_RESULT` | `confirm`, `never_confirm`, `technical_failure` | `confirm` | Resultado da cobrança PIX. |
| `MOCK_PIX_X_CONFIRM_DELAY_MS` | inteiro de `0` a `300000` | `3000` | Espera até o PIX ficar `PAID` e o webhook ser chamado. |
| `MOCK_ANTIFRAUD_PRIMARY_RESULT`, `MOCK_ANTIFRAUD_SECONDARY_RESULT` | `approve`, `deny`, `review` | `approve` | Decisão do motor. |
| `MOCK_BANK_X_RESULT` | `pay`, `out_of_hours`, `no_balance`, `disabled`, `definitive_error` | `pay` | Comportamento do banco (ver abaixo). |
| `MOCK_BANK_X_REOPEN_SECONDS` | inteiro de `0` a `86400` | `60` | Duração do fechamento do banco em `out_of_hours`. |
| `WEBHOOK_BASE_URL` | URL `http(s)://`, **sem** `/webhooks` | vazio | Destino dos webhooks. Vazio: o webhook não é enviado (aviso no log). |
| `WEBHOOK_SECRET_CARD_A`, `_CARD_B`, `_PIX_A`, `_PIX_B` | texto | vazio | Segredo HMAC de cada gateway. Vazio: o webhook daquele gateway não é enviado. |
| `FRONTEND_ORIGIN` | origem `http(s)://` (sem `*`) | `http://localhost:5173` | Única origem aceita pelo CORS da 8091. |

## Placas

Qualquer placa válida (`ABC1234` ou Mercosul `ABC1D23`, em qualquer caixa) recebe os débitos do `task.pdf`, com a placa em caixa alta no retorno. `ZZZ0000` devolve a lista de débitos vazia. Placa inválida na consulta: `400`.

## Contratos

Erro (JSON, também no Provedor B): `{"erro": {"codigo": "...", "mensagem": "..."}}`. Códigos: `invalid_plate` (400), `invalid_xml` (400), `invalid_request` (422), `payload_too_large` (413), `provider_unavailable` (503). Parceiros de pagamento: `unknown_partner` (404, gateway, motor ou banco desconhecido no caminho), `invalid_token` (422), `gateway_unavailable` (503), `charge_not_found` e `payment_not_found` (404), `bank_closed`, `bank_disabled`, `insufficient_balance` (409) e `payment_rejected` (422).

### `GET /provider-a/debts/{plate}` — JSON

```json
{
  "vehicle": "ABC1234",
  "debts": [
    {"type": "IPVA", "amount": 1500.0, "due_date": "2024-01-10"},
    {"type": "MULTA", "amount": 300.5, "due_date": "2024-02-15"}
  ]
}
```

Placa sem débitos: `"debts": []`.

### `GET /provider-b/debts/{plate}` — XML (`application/xml`)

```xml
<?xml version='1.0' encoding='utf-8'?>
<response>
  <plate>ABC1234</plate>
  <debts>
    <debt>
      <category>IPVA</category>
      <value>1500.00</value>
      <expiration>2024-01-10</expiration>
    </debt>
    <debt>
      <category>MULTA</category>
      <value>300.50</value>
      <expiration>2024-02-15</expiration>
    </debt>
  </debts>
</response>
```

Placa sem débitos: `<debts />`.

### `POST /provider-a/bills` — JSON

Entrada (`original_amount` e `updated_amount` aceitam número ou texto, positivo, até 2 casas; `due_date` em `YYYY-MM-DD`). O `updated_amount` (valor com juros) é **obrigatório**: o boleto é emitido nesse valor, não no original (sem ele: `422 invalid_request`):

```json
{
  "plate": "ABC1234",
  "debt": {"type": "IPVA", "original_amount": 1500.00, "updated_amount": 1800.00, "due_date": "2024-01-10"}
}
```

Saída (sempre `200` quando o provedor responde; o resultado vai em `status`):

```json
{
  "plate": "ABC1234",
  "status": "ISSUED",
  "barcode": "01234567890123456789012345678901234567890123",
  "amount": 1800.0
}
```

### `POST /provider-b/bills` — XML

Entrada (mesmos nomes de campo do Provedor B na consulta, mais `<updated_value>`, o valor atualizado, **obrigatório**):

```xml
<request>
  <plate>ABC1234</plate>
  <debt>
    <category>IPVA</category>
    <value>1500.00</value>
    <updated_value>1800.00</updated_value>
    <expiration>2024-01-10</expiration>
  </debt>
</request>
```

Saída (`200`, `application/xml`):

```xml
<?xml version='1.0' encoding='utf-8'?>
<response>
  <plate>ABC1234</plate>
  <status>ISSUED</status>
  <barcode>01234567890123456789012345678901234567890123</barcode>
  <value>1800.00</value>
</response>
```

### `status` do boleto (igual nos dois provedores)

Os valores são os mesmos do evento `bills.completed`. O `amount` (A) ou `value` (B) é o valor do débito **no provedor**. O pedido leva o valor original e o atualizado; o provedor trabalha com o **atualizado** (`updated_amount` / `<updated_value>`).

| `MOCK_PROVIDER_X_BILL_RESULT` | `status` | `barcode` | `amount` / `value` |
|---|---|---|---|
| `ok` | `ISSUED` | 44 dígitos, fixo para o mesmo débito e valor atualizado | `updated_amount` pedido |
| `amount_changed` | `AMOUNT_CHANGED` | `null` (A) ou elemento ausente (B) | valor atual do provedor: `updated_amount` × 1,10, arredondado em 2 casas |
| `already_paid` | `ALREADY_PAID` | `null` (A) ou elemento ausente (B) | `updated_amount` pedido |

## Gateways de pagamento, antifraude e bancos

Valores em dinheiro: texto com 2 casas nas respostas (`"1234.50"`). Na entrada aceita número ou texto, positivo, até 2 casas. Campos desconhecidos na entrada são ignorados. Datas em ISO 8601 UTC (`2024-05-10T12:00:00Z`). Nenhuma resposta ou log traz dado de cartão.

`Idempotency-Key` (cabeçalho obrigatório nos `POST` de cobrança e de pagamento): de 1 a 128 caracteres entre letras, números e `. _ : -` (ausente ou inválida: `422 invalid_request`). A mesma chave no mesmo gateway ou banco devolve **o resultado da primeira chamada**, mesmo que o corpo mude, sem nova cobrança, pagamento ou webhook. Chaves de gateways diferentes não se misturam. No `GET .../{chave}`, a chave vai no caminho.

Um id desconhecido no caminho (`card-z`, `bank-c`...) responde `404 unknown_partner`.

### `POST /card-gateway/{card-a|card-b}/tokens` — porta **8091**

Chamado pelo navegador (CORS só para `FRONTEND_ORIGIN`, método `POST`, cabeçalho `Content-Type`). Não existe na 8090.

```json
{"number": "4111111111111111", "holder_name": "Maria Silva", "expiry_month": 12, "expiry_year": 2030, "cvv": "123"}
```

Resposta `201` (com `Cache-Control: no-store`):

```json
{"token": "tok_card-a_Kq3x...random"}
```

- `number`: de 13 a 19 dígitos (espaços e hífens são aceitos), com dígito verificador (Luhn) válido. `holder_name`: de 1 a 100 caracteres. `expiry_month`: 1 a 12. `expiry_year`: o cartão não pode estar vencido (vale até o fim do mês). `cvv`: 3 ou 4 dígitos.
- Dado inválido: `422 {"erro": {"codigo": "invalid_request", "mensagem": "Invalid card data: <campo>."}}`. A mensagem só cita o **nome** do campo (`number`, `holder_name`, `expiry_month`, `expiry_year`, `cvv` ou `body`), nunca o valor. Corpo acima de 16 KB: `413 payload_too_large`.
- O número e o `cvv` não são guardados nem logados. Só o token e o gateway que o emitiu ficam em memória.
- O token só vale no gateway que o emitiu. O token pode ser usado em mais de uma cobrança, e não expira.

### `POST /card-gateway/{card-a|card-b}/charges` — porta 8090

Cabeçalho `Idempotency-Key`. Entrada (`installments` de 1 a 12; `token` vindo da tokenização no **mesmo** gateway):

```json
{"order_id": "6f1c...", "amount": "1234.50", "installments": 3, "token": "tok_card-a_...", "external_reference": "<protocol_id>:<trace_id>"}
```

`external_reference` é opcional (texto opaco de 1 a 128 caracteres, que o mock não interpreta). É guardado com a cobrança e devolvido no webhook `CHARGEBACK`.

Saída `200` (aprovada ou recusada; recusa **não** é erro de HTTP):

```json
{"id": "ch_...", "status": "APPROVED", "amount": "1234.50", "installments": 3, "order_id": "6f1c...", "decline_reason": null}
```

`status` é `APPROVED` ou `DECLINED` (`decline_reason` = `card_declined`). Token desconhecido ou de outro gateway: `422 invalid_token`.

| `MOCK_CARD_X_RESULT` | Efeito |
|---|---|
| `approve` | `APPROVED`. |
| `decline` | `DECLINED`. |
| `technical_failure` | `503 gateway_unavailable` em **todas** as rotas do gateway (inclusive o `GET`). Nada é registrado. |
| `slow` | A cobrança é registrada e aprovada, mas a resposta demora `MOCK_CARD_X_DELAY_MS`. Quem der timeout encontra a cobrança no `GET`. |

Com `MOCK_CARD_X_CHARGEBACK=true`, cada cobrança aprovada chama o webhook `CHARGEBACK` (uma vez só, mesmo com a chave repetida), com `payment_id` = `id` da cobrança.

### `GET /card-gateway/{card-a|card-b}/charges/{chave}`

`200` com o mesmo corpo da cobrança feita com aquela `Idempotency-Key`; `404 charge_not_found` se não houver.

### `POST /pix-gateway/{pix-a|pix-b}/charges`

Cabeçalho `Idempotency-Key`. Entrada:

```json
{"order_id": "6f1c...", "amount": "95.00", "external_reference": "<protocol_id>:<trace_id>"}
```

`external_reference` é opcional (texto opaco de 1 a 128 caracteres, que o mock não interpreta). É guardado com a cobrança e devolvido no webhook `PAID`.

Saída `200`:

```json
{"id": "pix_...", "status": "PENDING", "amount": "95.00", "order_id": "6f1c...", "pix_code": "00020126mockpix...", "expires_at": "2024-05-10T12:30:00Z"}
```

`pix_code` é um texto opaco (copia e cola falso). `expires_at` é 30 minutos depois da cobrança.

| `MOCK_PIX_X_RESULT` | Efeito |
|---|---|
| `confirm` | Fica `PENDING`; depois de `MOCK_PIX_X_CONFIRM_DELAY_MS` vira `PAID` e o mock chama o webhook `PAID`. |
| `never_confirm` | Fica `PENDING` para sempre, sem webhook. |
| `technical_failure` | `503 gateway_unavailable` em todas as rotas do gateway. Nada é registrado. |

### `GET /pix-gateway/{pix-a|pix-b}/charges/{chave}`

`200` com o mesmo corpo da cobrança, com o `status` atual (`PENDING` ou `PAID`); `404 charge_not_found` se não houver.

### Webhooks (PIX pago e chargeback do cartão)

`POST {WEBHOOK_BASE_URL}/webhooks/{gateway}`, em que `{gateway}` é `card-a`, `card-b`, `pix-a` ou `pix-b`. Cabeçalhos:

- `Content-Type: application/json`.
- `X-Timestamp`: Unix epoch em segundos.
- `X-Signature`: HMAC-SHA256 em hexadecimal minúsculo de `"<X-Timestamp>." + corpo bruto` (os bytes exatos enviados), com o segredo `WEBHOOK_SECRET_{CARD,PIX}_{A,B}` do gateway.

Corpo (compacto, sem espaços):

```json
{"event": "PAID", "payment_id": "pix_...", "order_id": "6f1c...", "external_reference": "<protocol_id>:<trace_id>", "occurred_at": "2024-05-10T12:00:03Z"}
```

- `external_reference` é o texto enviado na cobrança, devolvido sem mudança. Só aparece quando a cobrança o enviou; sem ele o corpo é o mesmo de antes (webhook sem o campo continua válido). Como faz parte do corpo, a assinatura o cobre.
- `event`: `PAID` (PIX) ou `CHARGEBACK` (cartão). `payment_id` é o `id` da cobrança no gateway; `order_id` é o enviado na cobrança.
- Resposta `2xx` do destino = entregue. `5xx`, `408`, `429` ou erro de rede: até 5 tentativas, esperando 1, 2, 4 e 8 s, cada uma com novo `X-Timestamp` e nova assinatura (o corpo é o mesmo). Outro `4xx`: desiste na hora. O `occurred_at` é o do evento, não o da tentativa.
- Sem `WEBHOOK_BASE_URL` ou sem o segredo do gateway, o webhook não é enviado e o mock registra um aviso.

### `POST /antifraud/{primary|secondary}/analyses`

Entrada:

```json
{"order_id": "6f1c...", "amount": "95.00", "method": "PIX"}
```

`method` é opcional. Saída `200`:

```json
{"analysis_id": "af_...", "decision": "DENY", "reason": "fraud_suspected"}
```

| `MOCK_ANTIFRAUD_X_RESULT` | `decision` | `reason` |
|---|---|---|
| `approve` | `APPROVE` | `null` |
| `deny` | `DENY` | `fraud_suspected` |
| `review` | `REVIEW` | `manual_review_required` |

### `GET /banks/{bank-a|bank-b}/status`

```json
{"open": false, "next_open_at": "2024-05-10T12:01:00Z", "active": true, "has_balance": true}
```

`next_open_at` é `null` quando o banco está aberto.

### `POST /banks/{bank-a|bank-b}/payments`

Cabeçalho `Idempotency-Key` (o `item_id`). Entrada (`barcode` com 44 a 48 dígitos):

```json
{"amount": "1500.00", "barcode": "01234567890123456789012345678901234567890123"}
```

Saída `200`:

```json
{"payment_id": "pay_...", "status": "PAID", "receipt": "RCP-A-6CD30612DC81", "amount": "1500.00", "barcode": "0123...", "paid_at": "2024-05-10T12:00:00Z"}
```

Pagamento recusado não é guardado: a mesma chave pode ser usada de novo depois.

| `MOCK_BANK_X_RESULT` | `GET status` | `POST payments` |
|---|---|---|
| `pay` | aberto, ativo, com saldo | `200 PAID` |
| `out_of_hours` | `open: false` e `next_open_at` = primeira chamada + `REOPEN_SECONDS`. Passado esse prazo, o banco abre e continua aberto (até o valor da variável mudar e voltar) | `409 bank_closed` enquanto fechado; depois `200 PAID` |
| `no_balance` | `has_balance: false` | `409 insufficient_balance` |
| `disabled` | `active: false` | `409 bank_disabled` |
| `definitive_error` | aberto, ativo, com saldo | `422 payment_rejected` (erro definitivo, não adianta tentar de novo) |

### `GET /banks/{bank-a|bank-b}/payments/{chave}`

`200` com o mesmo corpo do pagamento feito com aquela `Idempotency-Key`; `404 payment_not_found` se não houver.

## Falhas simuladas

- `slow`: o mock espera `DELAY_MS` antes de responder. O timeout acontece no cliente, pela rede.
- `unavailable`: `503` com o corpo de erro padrão, sem consultar dados.
- Nos gateways de pagamento, `technical_failure` e `slow` fazem o mesmo papel (ver as tabelas acima).

## Dependências travadas

`requirements.lock` fixa, com hashes, as dependências de terceiros dos mocks. O Dockerfile instala com `pip install --require-hashes`. Depois de mudar o `pyproject.toml`, regenere com o [uv](https://docs.astral.sh/uv/):

```bash
uv pip compile pyproject.toml --generate-hashes --universal --python-version 3.13 \
  --custom-compile-command "see README.md" -o requirements.lock
```
