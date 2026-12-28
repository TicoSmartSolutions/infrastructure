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

## Testando os fluxos no frontend

Com o ambiente no ar, abra <http://localhost:5173>. Tudo é feito pela tela. O terminal só serve para mudar o comportamento dos parceiros simulados e conferir os logs.

### Antes de começar

- **Use uma placa nova a cada cenário** (formato `ABC1234` ou `ABC1D23`). O resultado fica em cache por 25 min e um débito só pode estar em um pedido ativo ou pago. Qualquer placa válida recebe os mesmos débitos.
- **Valores esperados** (o `.env.example` fixa `REFERENCE_DATE=2024-05-10`): IPVA R$ 1.500,00 → R$ 1.800,00; multa R$ 300,50 → R$ 555,93; total R$ 2.355,93 (R$ 2.238,13 no PIX).
- **Cartão de teste:** número `5395284776171862`, nome `Maria Silva`, validade `12` / `2030`, código `123`.
- **Erros:** a tela mostra o "Código de rastreio", que é o `trace_id` (ver [Rastrear um fluxo](#rastrear-um-fluxo-pelo-trace_id)).

### Mudar o comportamento dos parceiros

Os cenários de falha usam as variáveis `MOCK_*` (lista completa no `.env.example`). Edite o `local/.env` e recrie só o mock:

```bash
docker compose -f local/docker-compose.yml up -d mock-providers
```

Também dá para passar a variável só no comando, sem editar o arquivo (para voltar, rode o comando sem ela):

```bash
MOCK_PROVIDER_A_FAILURE=unavailable docker compose -f local/docker-compose.yml up -d mock-providers
```

Depois de cada cenário, volte ao padrão e espere cerca de 30 s: o circuit breaker de um parceiro que falhou pode continuar aberto.

### 1. Consulta de débitos

1. Na tela inicial, preencha **Placa do veículo** e clique em **Consultar débitos**.
2. A tela mostra o **Protocolo** e o aviso "Em breve você será notificado quando seus débitos estiverem prontos.". Ela se atualiza sozinha a cada 2 s.
3. Em poucos segundos aparecem a tabela **Débitos**, o **Resumo** e **Como você quer pagar?**, com PIX e parcelas no cartão.

| Outro teste | O que a tela mostra |
|---|---|
| Consultar a placa `ZZZ0000` | "Nenhum débito encontrado" |
| Consultar uma placa incompleta, como `ABC12` | "Placa inválida. Use o formato ABC1234 ou ABC1D23." |
| Copiar o protocolo, voltar à tela inicial e usar **Já tem um protocolo?** → **Ver consulta** | O mesmo resultado, mesmo depois de o cache expirar |

O pagamento só é aceito até 30 min depois da resposta do provedor. Depois disso, a tela pede uma nova consulta.

### 2. Consulta demorada e aviso de resultado não lido

Variáveis: `MOCK_PROVIDER_A_FAILURE=slow` e `MOCK_PROVIDER_A_DELAY_MS=30000`.

1. Consulte uma placa nova. A tela fica aguardando por cerca de 30 s.
2. Antes de terminar, abra outra aba e consulte a mesma placa. A tela mostra "Sua consulta já está em andamento. Em breve você será notificado.", com o mesmo protocolo. Os provedores não são chamados de novo.
3. Depois de cerca de 30 s, o resultado aparece.
4. Para ver o aviso, consulte outra placa nova e **feche a aba** logo em seguida. Cerca de 40 s depois, o aviso aparece uma vez no log (não há e-mail nem push):

```bash
docker compose -f local/docker-compose.yml logs debts-search-api | grep search_notification
```

Com a tela aberta não há aviso, porque ela lê o resultado assim que fica pronto.

### 3. Falhas dos provedores de débitos

| Cenário | Variáveis | O que a tela mostra |
|---|---|---|
| Provedor A fora do ar | `MOCK_PROVIDER_A_FAILURE=unavailable` | Resultado normal em poucos segundos, vindo do Provedor B |
| Provedor A lento além do limite | `MOCK_PROVIDER_A_FAILURE=slow` e `MOCK_PROVIDER_A_DELAY_MS=150000` | Aguarda o A por 120 s e, em cerca de 2 min, mostra o resultado do B |
| Os dois fora do ar | `MOCK_PROVIDER_A_FAILURE=unavailable` e `MOCK_PROVIDER_B_FAILURE=unavailable` | "Não foi possível obter a consulta", com o protocolo |

A troca de provedor não aparece na tela. Para conferir:

```bash
docker compose -f local/docker-compose.yml logs fetcher-orchestrator-api fetch-strategies | grep <protocolo>
```

No último cenário, volte ao padrão, espere cerca de 30 s e clique em **Tentar novamente** para refazer a busca.

### 4. Opções de pagamento indisponíveis

1. Pare o serviço de pagamentos: `docker compose -f local/docker-compose.yml stop payments-api`.
2. Consulte uma placa nova. Os débitos aparecem, mas no lugar das opções a tela mostra "Opções de pagamento indisponíveis".
3. Suba o serviço: `docker compose -f local/docker-compose.yml start payments-api`.
4. Espere cerca de 30 s e clique em **Tentar novamente**.

### 5. Pagamento com PIX

1. No resultado da consulta, escolha o que pagar e clique em **Ir para o pagamento**.
2. Escolha **PIX** e clique em **Gerar PIX**.
3. A tela **Pedido** mostra "Aguardando pagamento" e o código em **Pague com PIX**. Não precisa pagar: o mock confirma sozinho em cerca de 3 s (`MOCK_PIX_A_CONFIRM_DELAY_MS=3000`), por webhook.
4. A situação passa para "Pagamento confirmado, quitando os débitos" e depois "Débitos quitados". Cada débito vai de "Na fila" até "Quitado".

| Cenário | Variáveis | O que a tela mostra |
|---|---|---|
| Troca de gateway | `MOCK_PIX_A_RESULT=technical_failure` | Igual ao fluxo normal; o PIX é gerado no `pix-b` |
| Os dois gateways fora | `MOCK_PIX_A_RESULT=technical_failure` e `MOCK_PIX_B_RESULT=technical_failure` | "Aguardando pagamento" sem código, o motivo "O gateway de pagamento está indisponível. Tente novamente." e **Pagar novamente** |
| PIX não confirmado | `MOCK_PIX_A_RESULT=never_confirm` | Fica em "Aguardando pagamento" e, depois de 30 min, "Expirado" |

A troca de gateway não aparece na tela. Para conferir:

```bash
docker compose -f local/docker-compose.yml logs checkout | grep "gateway failed before charging"
```

Com os dois gateways fora, volte ao padrão, espere cerca de 30 s e use **Pagar novamente** no mesmo pedido.

### 6. Pagamento com cartão de crédito

1. Clique em **Ir para o pagamento** e escolha **Somente IPVA** e **Cartão de crédito**.
2. Preencha o cartão de teste, escolha 6 parcelas (R$ 347,91 cada) e clique em **Pagar com cartão**.
3. A aprovação é imediata: "Pagamento confirmado, quitando os débitos" e depois "Débitos quitados".

O navegador envia o número do cartão direto à tokenização (porta 8091). A API recebe só o token.

| Cenário | Variáveis | O que a tela mostra |
|---|---|---|
| Troca de gateway | `MOCK_CARD_A_RESULT=technical_failure` | Aprovado normalmente: o frontend tokeniza de novo no `card-b` e repete sozinho |
| Os dois gateways fora | `MOCK_CARD_A_RESULT=technical_failure` e `MOCK_CARD_B_RESULT=technical_failure` | "Aguardando pagamento" com o motivo e **Pagar novamente** |
| Cartão recusado | `MOCK_CARD_A_RESULT=decline` | "Pagamento recusado", na própria tela de pagamento. O `card-b` não é tentado |
| Chargeback | `MOCK_CARD_A_RESULT=approve` e `MOCK_CARD_A_CHARGEBACK=true` | Nada muda: o pedido é quitado normalmente |

Para conferir a troca de gateway, abra a aba **Rede** do navegador (F12): há uma tokenização no `card-a`, outra no `card-b` e um segundo pedido de pagamento.

O chargeback chega cerca de 3 s depois da aprovação. Ele só preenche `chargeback_at` e gera um log:

```bash
docker compose -f local/docker-compose.yml logs payments-api | grep chargeback_received

docker compose -f local/docker-compose.yml exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT plate, status, chargeback_at FROM payments.orders WHERE chargeback_at IS NOT NULL;"'
```

### 7. Análise antifraude

Defina as variáveis `MOCK_ANTIFRAUD_PRIMARY_RESULT` e `MOCK_ANTIFRAUD_SECONDARY_RESULT` e faça um pagamento:

|Primário|Secundário|Resultado da compra|`outcome` no log|
|--------|----------|-------------------|----------------|
|`approve`|não é consultado|segue para a cobrança|`APPROVED`|
|`deny`|não é consultado|recusada|`DENIED`|
|`review`|`approve`|segue para a cobrança|`APPROVED`|
|`review`|`deny`|recusada|`DENIED`|
|`review`|`review`|recusada, porque ninguém resolveu a revisão, futuramente vai para o backoffice para revisão manual|`REVIEW_REFUSED`|

Quando a compra é recusada:
- A tela mostra "Pagamento recusado", com o motivo "O pagamento não foi aprovado pela análise de segurança.".
- Nada é cobrado e nenhum outro gateway é tentado.
- Os débitos são liberados para um novo pedido.

Se o primário falhar tecnicamente (timeout ou fora do ar), o secundário também não é chamado. A compra é recusada com `antifraud_unavailable`. O mock não tem um valor para simular essa falha no antifraude, só `approve`, `deny` e `review`.

Logs:
```sh
docker compose -f local/docker-compose.yml logs checkout | grep "antifraud evaluated"
```

### 8. Débito já em outro pedido

1. Depois de pagar, na tela **Pedido**, clique em **Ver a consulta**.
2. Clique em **Ir para o pagamento** e tente pagar de novo.
3. A tela mostra "Não foi possível concluir o pagamento", porque o débito já está em um pedido (409 `DEBITO_JA_EM_PEDIDO`).

Para repetir as demonstrações, use outra placa ou apague o banco com `down -v`.

### 9. Liquidação dos débitos (boleto e banco)

Depois que o pagamento é confirmado, o sistema quita os débitos sozinho, em duas etapas por débito: **gera o boleto** no provedor que informou o débito e **paga o boleto** em um banco. Os provedores e os bancos (A e B) são simulados. A forma de pagamento do cliente (PIX ou cartão) não muda a liquidação.

#### Regras testadas

| Regra | O que vale |
|---|---|
| R1. Um débito por vez | Na ordem de vencimento: IPVA e depois Multa. Enquanto o primeiro não termina (mesmo "Agendado"), o segundo fica "Na fila". "Análise manual" conta como terminado. |
| R2. Ordem dos bancos | IPVA: Banco A, depois B. Multa: Banco B, depois A. O segundo é o **plano B**. |
| R3. Plano B | Banco fora do horário, desativado ou sem saldo é pulado, e o outro paga **na hora**, sem espera. |
| R4. Nenhum banco pode pagar | O débito fica "Agendado". Se algum banco está fora do horário, tenta de novo na reabertura; se não, em 5 min. |
| R5. Limite de tentativas | São 5 para o boleto e 5 para o banco, em cada débito. Na 5ª falha, vai para "Análise manual". |
| R6. Recusa definitiva | O débito vai direto para "Análise manual": o outro banco não é usado e não há nova tentativa. |
| R7. Nunca pagar duas vezes | Sem saber se o débito já foi pago, o sistema **não** paga: agenda, espera 60 s e confere de novo. |
| R8. Problema no boleto | Valor mudou ou débito já pago: "Análise manual", sem chamar banco. Provedor fora do ar: novas tentativas depois de 30 s, 2 min, 10 min e 30 min. |
| R9. Fim do pedido | Todos quitados: "Débitos quitados". Se algum ficou em "Análise manual": "Pendência em análise". |

#### Como executar cada cenário

Uma vez em cada terminal, na raiz deste repositório, crie o atalho `mocks`, que recria os parceiros simulados com as variáveis informadas:

```bash
mocks() { env "$@" docker compose -f local/docker-compose.yml up -d --force-recreate --wait mock-providers; }
```

Para cada cenário:

1. No frontend, consulte uma **placa nova**.
2. Rode o comando do cenário.
3. Clique em **Ir para o pagamento**, escolha **Total (IPVA e multas)** e **PIX** e clique em **Gerar PIX**. O mock confirma em cerca de 3 s.
4. Acompanhe a situação e o motivo de cada débito na tela **Pedido**.
5. Confira no banco de dados **qual banco pagou** (a tela não mostra) e quantas tentativas houve. Troque `ABC1234` pela placa:

   ```bash
   docker compose -f local/docker-compose.yml exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT i.debt_type, i.status, i.bank, i.bill_attempts, i.settlement_attempts, i.status_reason FROM payments.order_items i JOIN payments.orders o ON o.id = i.order_id WHERE o.plate = '\''ABC1234'\'' ORDER BY i.position;"'
   ```

6. Volte ao padrão:

   ```bash
   mocks MOCK_BANK_A_RESULT=pay MOCK_BANK_B_RESULT=pay
   ```

As variáveis que o comando não informa vêm do `local/.env`: deixe nele as `MOCK_PROVIDER_*` no padrão do `.env.example`. Para ver cada tentativa no log (`result`, `reason`, `settled_by` e `attempt`):

```bash
docker compose -f local/docker-compose.yml logs settlement-worker | grep "settlement evaluated"
```

#### A. Fluxo normal e plano B (R1, R2, R3)

Em todos, os dois débitos ficam "Quitado" e o pedido "Débitos quitados" em cerca de 10 s. O que muda é o banco que pagou (coluna `bank`).

| Cenário | Comando | Banco do IPVA | Banco da Multa |
|---|---|---|---|
| 1. Tudo normal | `mocks MOCK_BANK_A_RESULT=pay MOCK_BANK_B_RESULT=pay` | `bank-a` | `bank-b` |
| 2. Banco A sem saldo | `mocks MOCK_BANK_A_RESULT=no_balance MOCK_BANK_B_RESULT=pay` | `bank-b` (plano B) | `bank-b` |
| 3. Banco B sem saldo | `mocks MOCK_BANK_A_RESULT=pay MOCK_BANK_B_RESULT=no_balance` | `bank-a` | `bank-a` (plano B) |
| 4. Banco A desativado | `mocks MOCK_BANK_A_RESULT=disabled MOCK_BANK_B_RESULT=pay` | `bank-b` (plano B) | `bank-b` |
| 5. Banco A fora do horário | `mocks MOCK_BANK_A_RESULT=out_of_hours MOCK_BANK_B_RESULT=pay` | `bank-b` (plano B) | `bank-b` |

#### B. Nenhum banco pode pagar (R1, R4, R5)

Em todos, o IPVA fica "Agendado" e a Multa "Na fila".

**6. Os dois fora do horário**

```bash
mocks MOCK_BANK_A_RESULT=out_of_hours MOCK_BANK_B_RESULT=out_of_hours
```

- Motivo: "O banco está fora do horário. O pagamento será feito no próximo horário disponível."
- Os bancos reabrem em 60 s (`MOCK_BANK_A_REOPEN_SECONDS` e `MOCK_BANK_B_REOPEN_SECONDS`) e o pedido é quitado: IPVA no `bank-a`, Multa no `bank-b`.
- A tela pode voltar uma vez para "Agendado" antes de quitar, porque o mock informa a reabertura sem os milissegundos. Por isso `settlement_attempts` do IPVA pode chegar a 3.

**7. Sem saldo ou desativado, e o banco volta**

```bash
mocks MOCK_BANK_A_RESULT=no_balance MOCK_BANK_B_RESULT=disabled
```

- Motivo: "O banco está indisponível. Vamos tentar de novo automaticamente."
- Volte ao padrão (passo 6). O pedido é quitado na próxima tentativa, em até 5 min.

**8. Tentativas esgotadas**

Mesmo comando do cenário 7, **sem** voltar ao padrão:

- Depois de cerca de 20 min (5 tentativas), o IPVA vai para "Análise manual": "Não conseguimos pagar este débito após várias tentativas. Nossa equipe vai analisar o caso."
- Só então a Multa começa, com as 5 tentativas dela. Depois de mais 20 min, o pedido fica em "Pendência em análise".
- Para não esperar os 40 min, volte ao padrão quando o IPVA for para análise: a Multa é quitada na próxima tentativa e o pedido fica em "Pendência em análise".

#### C. Recusa definitiva do banco (R2, R6, R9)

O débito recusado mostra "Não foi possível liquidar este débito. Nossa equipe vai analisar o caso.", com `payment_rejected` no banco de dados e uma só tentativa. O pedido fica em "Pendência em análise".

| Cenário | Comando | IPVA | Multa |
|---|---|---|---|
| 9. Banco A recusa | `mocks MOCK_BANK_A_RESULT=definitive_error MOCK_BANK_B_RESULT=pay` | "Análise manual" (`bank-a`): o B não é tentado | "Quitado" (`bank-b`, o primeiro da Multa) |
| 10. Banco B recusa | `mocks MOCK_BANK_A_RESULT=pay MOCK_BANK_B_RESULT=definitive_error` | "Quitado" (`bank-a`) | "Análise manual" (`bank-b`): o A não é tentado |
| 11. Os dois recusam | `mocks MOCK_BANK_A_RESULT=definitive_error MOCK_BANK_B_RESULT=definitive_error` | "Análise manual" (`bank-a`) | "Análise manual" (`bank-b`) |

#### D. Banco sem resposta (R7)

**12. Não dá para saber se o débito já foi pago**

1. Consulte uma placa nova, feche os dois bancos por 2 min e pague:

   ```bash
   mocks MOCK_BANK_A_RESULT=out_of_hours MOCK_BANK_B_RESULT=out_of_hours MOCK_BANK_A_REOPEN_SECONDS=120 MOCK_BANK_B_REOPEN_SECONDS=120
   ```

2. Quando o IPVA ficar "Agendado", derrube os parceiros:

   ```bash
   docker compose -f local/docker-compose.yml stop mock-providers
   ```

3. Cerca de 2 min depois do pagamento, o motivo muda para "Estamos confirmando o pagamento deste débito com o banco.".
4. Volte ao padrão (passo 6). Em até 60 s o pedido é quitado. Se os parceiros ficarem fora por mais uns 4 min, o IPVA vai para "Análise manual" com o mesmo motivo, para alguém conferir com o banco.

O mock não simula uma queda **no meio** do pagamento. Esse caso é coberto pelos testes automatizados do `payment-strategies` (`tests/settlement/test_settlement_plan_b.py`).

#### E. Problemas no boleto (R5, R8, R9)

| Cenário | Comando | O que a tela mostra |
|---|---|---|
| 13. Valor do boleto mudou | `mocks MOCK_PROVIDER_A_BILL_RESULT=amount_changed MOCK_PROVIDER_B_BILL_RESULT=amount_changed` | Os dois em "Análise manual": "O valor deste débito mudou no órgão responsável. Nossa equipe vai analisar o caso." |
| 14. Débito já pago no órgão | `mocks MOCK_PROVIDER_A_BILL_RESULT=already_paid MOCK_PROVIDER_B_BILL_RESULT=already_paid` | Os dois em "Análise manual": "Este débito já consta como pago no órgão responsável. Nossa equipe vai analisar o caso." |
| 15. Provedor fora do ar na hora do boleto | `mocks MOCK_PROVIDER_A_FAILURE=unavailable MOCK_PROVIDER_B_FAILURE=unavailable` | IPVA "Agendado": "O órgão responsável está indisponível. Vamos tentar de novo automaticamente." |

- Nos cenários 13 e 14, o pedido fica em "Pendência em análise" e nenhum banco é chamado (`bank` vazio e `settlement_attempts` 0).
- No cenário 15, o comando precisa rodar **depois** da consulta (com os provedores fora, não há consulta). Volte ao padrão logo após o primeiro "Agendado": o pedido é quitado na tentativa seguinte. Sem voltar, o IPVA vai para "Análise manual" depois de cerca de 42 min ("Não conseguimos gerar o boleto deste débito.") e a Multa repete o mesmo ciclo.

### 10. Circuit breaker (disjuntor) dos provedores de débitos

O *circuit breaker* (disjuntor) evita insistir em um provedor que está fora. Depois de **3 falhas seguidas**, o `fetcher-orchestrator-api` "abre o circuito" do provedor e, por **30 s**, não o escolhe: a consulta vai direto para o outro. Passado o prazo, a próxima consulta testa o provedor: se der certo, o circuito fecha; se falhar, abre por mais 30 s. Este cenário derruba o Provedor A.

Na tela, **o resultado aparece normalmente em todos os passos**, vindo do Provedor B quando o A não responde. O disjuntor só é visto nos logs, então acompanhe em um segundo terminal:

```bash
docker compose -f local/docker-compose.yml logs fetcher-orchestrator-api -f --tail 0 | grep -E "circuit breaker|fetcher selected"
```

Use uma placa nova em cada consulta: uma placa repetida vem do cache e não chama o provedor.

1. Faça uma consulta normal. O sucesso zera a contagem de falhas do Provedor A.
2. Derrube o Provedor A:

   ```bash
   MOCK_PROVIDER_A_FAILURE=unavailable docker compose -f local/docker-compose.yml up -d --wait mock-providers
   ```

3. Faça 3 consultas, esperando o resultado de cada uma. Em cada uma o log mostra `fetcher selected` com `provider_a` e depois com `provider_b`. Na terceira aparece `circuit breaker state changed`, de `CLOSED` para `OPEN`.
4. Religue o Provedor A e, assim que o comando terminar, faça outra consulta. Ela precisa acontecer em até 30 s depois da terceira falha:

   ```bash
   docker compose -f local/docker-compose.yml up -d --wait mock-providers
   ```

   **Mesmo com o A de volta, só o `provider_b` é escolhido**: o circuito continua aberto. No log, `tried` está vazio e `remaining_by_filter.circuit_breaker` cai de 2 para 1.
5. Espere 30 s e faça mais uma consulta. O `provider_a` é escolhido de novo, como teste, e o circuito muda de `HALF_OPEN` para `CLOSED`.

Para ver o estado salvo no banco (`OPEN`, falhas seguidas e hora da abertura):

```bash
docker compose -f local/docker-compose.yml exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT category, fetcher, state, consecutive_failures, opened_at FROM orchestrator.breaker_state ORDER BY category, fetcher;"'
```

- O banco continua mostrando `OPEN` depois dos 30 s, até chegar o resultado do teste.
- Se o A ainda estiver fora no passo 5, o teste falha, o circuito volta para `OPEN` e a consulta é atendida pelo B.
- O estado fica no banco: reiniciar o `fetcher-orchestrator-api` não fecha o circuito.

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
