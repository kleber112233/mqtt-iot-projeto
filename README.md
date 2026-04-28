# Casa Inteligente — Integração MQTT com Node-RED

Sistema de orquestração e visualização IoT para automação residencial, baseado em **MQTT + Node-RED + Dashboard 2**. O projeto demonstra a mesma solução funcionando em dois ambientes paralelos:

- **Local** — Eclipse Mosquitto + Node-RED rodando dentro de um GitHub Codespace
- **Cloud** — HiveMQ Cloud + Node-RED hospedado no FlowFuse

Os dois sistemas são independentes e usam o **mesmo simulador de dispositivos** apontando pra brokers diferentes.

---

## O que o sistema faz

- Simula **16 dispositivos IoT** (lâmpadas e tomadas inteligentes) distribuídos em 4 cômodos
- Consome dados de múltiplos dispositivos via MQTT e mantém estado consolidado em flow context
- Apresenta dashboard com **gauge de consumo total**, **gráfico de consumo por cômodo** e **16 switches bidirecionais** pra controle dos dispositivos
- Aceita comandos do dashboard que ligam/desligam dispositivos no broker, e reflete mudanças externas no broker de volta no dashboard

---

## Estrutura da casa simulada

| Cômodo | Lâmpadas | Tomadas (com dispositivo conectado) |
|---|---|---|
| **Sala** | Luminária teto (12W) · Abajur lateral (8W) | TV 4K (90W) · Ventilador (60W) |
| **Quarto** | Luminária teto (12W) · Abajur cabeceira (6W) | Ar-condicionado (1500W) · Carregador celular (10W) |
| **Cozinha** | Luminária teto (15W) · Foco sob armário (5W) | Geladeira (150W) · Microondas (1200W) |
| **Escritório** | Luminária teto (14W) · Luminária de mesa (7W) | Desktop PC (250W) · Monitor 27" (35W) |

A geladeira e o carregador são considerados **dispositivos estáveis** (excluídos da aleatoriedade) — refletindo o uso real desses equipamentos.

---

## Arquitetura

### Visão geral em camadas

A solução é organizada em três camadas independentes que se comunicam via MQTT:

```
┌─────────────────────────────┐
│      DISPOSITIVOS           │   16 sensores/atuadores simulados em Python
│   (publishers/subscribers)  │   Cada um publica status e escuta comandos
└──────────────┬──────────────┘
               │ MQTT (porta 1883 ou 8883/TLS)
               ▼
┌─────────────────────────────┐
│         BROKER              │   Mosquitto (local) ou HiveMQ Cloud
│  (mensageria pub/sub)       │   Hub central de mensagens
└──────────────┬──────────────┘
               │ MQTT
               ▼
┌─────────────────────────────┐
│    ORQUESTRAÇÃO & UI        │   Node-RED + Dashboard 2
│  (parse, agrega, exibe)     │   Pipeline de processamento + dashboard web
└─────────────────────────────┘
```

A separação em camadas permite trocar qualquer parte sem afetar as outras: pode-se trocar o broker (Mosquitto ↔ HiveMQ), trocar o frontend (Node-RED ↔ Grafana), ou substituir os dispositivos simulados por ESP32 reais sem alterar o restante.

### Estrutura de tópicos

O padrão hierárquico escolhido foi:

```
casa/<comodo>/<tipo>/<id>/<evento>
```

| Nível | Valores | Exemplo |
|---|---|---|
| `<comodo>` | `sala`, `quarto`, `cozinha`, `escritorio` | `sala` |
| `<tipo>` | `lampada`, `tomada` | `lampada` |
| `<id>` | `lamp01`, `lamp02`, `tom01`, `tom02` | `lamp01` |
| `<evento>` | `status` (publicado pelo dispositivo) ou `cmd` (recebido pelo dispositivo) | `status` |

**Por que essa estrutura?** Quatro critérios guiaram a decisão:

1. **Filtragem flexível com wildcards** — permite consultas como:
   - `casa/+/lampada/+/status` → todas as lâmpadas, qualquer cômodo
   - `casa/cozinha/#` → tudo que acontece na cozinha
   - `casa/+/+/+/cmd` → todos os comandos sendo enviados (útil pra logging/auditoria)

2. **Crescimento sem mudança de schema** — adicionar um novo cômodo (`varanda`), um novo tipo (`sensor_temp`) ou um novo dispositivo (`lamp03`) não exige mudar a estrutura.

3. **Separação semântica entre dado e ação** — `/status` (sensor→broker) e `/cmd` (broker→atuador) em sub-tópicos diferentes evita ambiguidade. Subscribers de leitura só assinam `/status`; controles só publicam em `/cmd`.

4. **Legibilidade** — `casa/sala/lampada/lamp01/status` lê-se naturalmente como "estado da lâmpada lamp01 da sala da casa".

**Alternativas descartadas:**

| Padrão | Por que foi descartado |
|---|---|
| `<id>/<estado>` plano | Perde organização; sem como filtrar por cômodo ou tipo |
| `<comodo>/<id>` sem tipo | Falha se IDs colidirem entre tipos (ex: lamp01 e tom01 com mesmo prefixo) |
| `<dispositivo>/<localizacao>` | Inverte o eixo principal; dificulta consultas por ambiente |

### QoS por tipo de mensagem

| Tipo de mensagem | Direção | QoS | Justificativa |
|---|---|---|---|
| Status do dispositivo | sensor → broker | **1** (at least once) | Entrega garantida; eventuais duplicações são inofensivas porque status apenas sobrescrevem o estado anterior |
| Comando para o dispositivo | dashboard → atuador | **2** (exactly once) | Comandos não devem duplicar — não queremos ligar a luz duas vezes ou aplicar dois ajustes de brilho |

QoS 0 (fire and forget) foi descartado: status perdidos resultariam em dashboard com dados desatualizados; comandos perdidos resultariam em atuadores não respondendo a cliques.

### Uso de Retain

| Tipo | Retain | Justificativa |
|---|---|---|
| Status | `true` | Quando dashboard ou novo subscriber se conecta, recebe imediatamente o último estado conhecido. Reconexões não perdem contexto. |
| Comando | `false` | Comandos são eventos pontuais, não estados. Um novo subscriber não deveria executar um comando antigo. |

### Formato do payload

Optou-se por JSON estruturado em vez de strings simples para extensibilidade futura.

**Status (publicado pelos dispositivos):**

```json
{
  "timestamp": "2026-04-28T20:14:05.123Z",
  "comodo": "sala",
  "tipo": "lampada",
  "id": "lamp01",
  "estado": "ON",
  "brilho": 80,
  "consumo_w": 9.6,
  "descricao": "Luminária de teto"
}
```

Para tomadas, o payload inclui também `dispositivo` (TV, Geladeira, etc.), `tensao_v` e `corrente_a`.

**Comandos (recebidos pelos dispositivos):**

JSON estruturado:
```json
{"acao": "ON", "brilho": 100}
```

Ou string simples (compatibilidade com clientes simples):
```
"ON" | "OFF" | "TOGGLE"
```

### Pipeline de processamento no Node-RED

```
[mqtt in casa/#]
       ↓
[Parse Tópico]                  filtra eventos !=status; extrai comodo/tipo/id
       ↓
[Atualizar Estado]              mantém flow.dispositivos; calcula consumoTotal e porComodo
       ↓
       ├──→ [Total para Dashboard]  (2 saídas)
       │        ├ saída 1 → ui-gauge + ui-text  (consumo total da casa)
       │        └ saída 2 → desconectado/debug
       │
       ├──→ [Roteador Sala]      (4 saídas, uma por dispositivo)
       │        └→ ui-switches → cmd-builders ┐
       ├──→ [Roteador Quarto]    similar      ├→ [mqtt out compartilhado, topic dinâmico]
       ├──→ [Roteador Cozinha]   similar      │
       └──→ [Roteador Escritório] similar     ┘

Independente:
[inject Tick 1s] → [Chart Tick]  →  ui-chart   (lê flow.porComodo)
```

**Decisões importantes do pipeline:**

- **Flow context (`flow.set/flow.get`) como "banco de dados em memória"** — o nó `Atualizar Estado` salva `flow.dispositivos`, `flow.consumoTotal` e `flow.porComodo`. Múltiplos consumidores leem essas variáveis sem precisar receber as mensagens originais. Decouple total entre origem e consumidor.

- **Roteador por cômodo (não por dispositivo)** — em vez de ter 16 funções de roteamento (uma por dispositivo), há 4 (uma por cômodo) com 4 saídas cada. Reduz repetição e mantém clareza visual.

- **mqtt out compartilhado** — todos os 16 cmd-builders desembocam em **um único nó mqtt out** que usa `msg.topic` dinamicamente. Reduz de 16 nós para 1, mantendo a configuração TLS/auth centralizada.

- **Chart desacoplado por timer** — o gráfico usa um nó `inject` periódico que lê o flow context, em vez de receber direto as mensagens MQTT. Garante cadência estável de pontos sem depender da rajada de mensagens do simulador.

### Bidirecionalidade do dashboard

Cada switch do dashboard atua simultaneamente como **display** e **controle**:

```
Caminho de display (status → tela):
broker → mqtt in → Parse → Atualizar Estado → Roteador → ui-switch (mostra ON/OFF)

Caminho de controle (clique → ação):
ui-switch (clique do usuário) → cmd-builder (monta topic) → mqtt out → broker
                                                                          ↓
                                                          simulador recebe cmd
                                                          atualiza estado interno
                                                          publica novo status
                                                                          ↓
                                                          loop volta pelo display
```

Pra evitar loop infinito, a propriedade `If msg arrives on input, pass through to output` do `ui-switch` está **desmarcada**. Assim, quando o display recebe input pra refletir estado, NÃO dispara o output (que enviaria comando).

### Sincronização de switches no Dashboard 2

O Dashboard 2 sincroniza estado entre widgets que compartilham o mesmo `Name` interno. Como os 4 cômodos têm dispositivos com Labels iguais ("Luminária Teto", por exemplo), foi necessário dar **Names únicos** a cada switch (ex: `Sala-Luminaria-Teto`, `Quarto-Luminaria-Teto`) mantendo os Labels visíveis iguais.

### Escalabilidade

**Capacidade atual:**

- 16 dispositivos × 1 publicação/s = ~16 msgs/s no broker
- Mosquitto/HiveMQ aguentam ordens de magnitude acima disso (10k+ msgs/s)
- Node-RED processa cada mensagem em microsegundos
- Dashboard renderiza 32+ widgets sem problema

**Como escalaria pra 100 dispositivos?**

| Componente | Mudança necessária |
|---|---|
| Estrutura de tópicos | Nenhuma — wildcards e níveis hierárquicos absorvem qualquer quantidade |
| Simulador | Apenas adicionar entradas no dicionário `CASA` no `simulador.py` |
| Pipeline Node-RED | Mantém-se igual; agregações continuam O(N) — irrelevante até milhares |
| Dashboard | Adicionar novos groups/widgets seguindo o mesmo padrão de Roteador por cômodo |
| Broker | Sem mudanças até 1000+ dispositivos |

**Pra escalas maiores (>1000 dispositivos):**

- **Particionamento por gateway** — cada gateway publica em `casa/<gateway>/<comodo>/...`, agregação distribuída
- **Múltiplos brokers em federação** — distribui carga entre brokers regionais
- **Substituir agregação Node-RED por DB time-series** — InfluxDB ou TimescaleDB pra histórico real

**Limites práticos atuais:**

| Recurso | Limite |
|---|---|
| HiveMQ Cloud Free | 100 conexões simultâneas, 10GB/mês de tráfego |
| FlowFuse Free | 1 instance, 1GB RAM |
| GitHub Codespace Free | 60h/mês ativo |

### Comparação dos dois cenários

| Aspecto | Codespace + Mosquitto | FlowFuse + HiveMQ |
|---|---|---|
| Latência | Localhost (sub-milissegundo) | Internet pública (10–50ms) |
| Disponibilidade | Apenas enquanto Codespace ativo | 24/7 (até limites do plano free) |
| Acesso externo | Requer port forwarding | Acessível de qualquer rede |
| TLS | Opcional (porta 1883) | Obrigatório (porta 8883) |
| Auth | `allow_anonymous true` | Username + senha obrigatórios |
| Custo | Gratuito (com limite de horas) | Gratuito (com limite de tráfego) |
| Caso de uso real | Desenvolvimento, demos offline | Produção, IoT distribuído |

---

## Pré-requisitos

- **Python 3.10+** e `paho-mqtt` (`pip install paho-mqtt`)
- Conta no [HiveMQ Cloud](https://console.hivemq.cloud/) (plano Serverless Free)
- Conta no [FlowFuse Cloud](https://app.flowfuse.cloud/) (plano Free)
- GitHub Codespace OU instalação local do Eclipse Mosquitto

---

## Cenário A — Codespace + Mosquitto + Node-RED local

Tudo rodando dentro de um único GitHub Codespace, sem dependências externas. Ideal pra desenvolvimento e demos offline.

### 1. Instalar Mosquitto e Node-RED no Codespace

```bash
sudo apt update
sudo apt install -y mosquitto mosquitto-clients
sudo npm install -g --unsafe-perm node-red
```

### 2. Criar config do Mosquitto

```bash
cat > mosquitto.conf <<EOF
listener 1883 0.0.0.0
allow_anonymous true
EOF
```

### 3. Subir os serviços (cada um em um terminal)

**Terminal 1 — Broker Mosquitto:**
```bash
mosquitto -c mosquitto.conf -v
```

**Terminal 2 — Node-RED:**
```bash
node-red
```

Após ver `Server now running at http://127.0.0.1:1880/`, abrir pela aba **PORTS** do VSCode (porta 1880).

**Terminal 3 — Simulador apontando pro Mosquitto local:**
```bash
pip install paho-mqtt
python simulador.py
```

### 4. Acessar o dashboard

```
https://<seu-codespace>-1880.app.github.dev/dashboard
```

---

## Cenário B — FlowFuse + HiveMQ Cloud

Versão "produção" do mesmo sistema, com Node-RED na nuvem (FlowFuse) e broker MQTT na nuvem (HiveMQ).

### 1. Configurações de conexão HiveMQ

| Campo | Valor |
|---|---|
| Host | `30da79e546744d5683a926238027d780.s1.eu.hivemq.cloud` |
| Port | `8883` (TLS obrigatório) |
| TLS | habilitado, com verificação de certificado do servidor |
| Username | `kleber` |
| Password | `Nodered12345678` |

> **Aviso de segurança**: essas credenciais são para fins de avaliação acadêmica. Em produção, **nunca** comite credenciais em repositórios; use variáveis de ambiente, secrets do GitHub ou serviços de gerenciamento de segredos.

### 2. Importar o fluxo no Node-RED do FlowFuse

1. Abrir o editor do Node-RED da sua instance
2. Instalar a paleta `@flowfuse/node-red-dashboard` em **Menu → Manage palette → Install**
3. Importar o JSON do fluxo via **Menu → Import → Clipboard**, escolhendo "new flow"
4. Reconfigurar o nó MQTT broker apontando pro HiveMQ:
   - Server: `30da79e546744d5683a926238027d780.s1.eu.hivemq.cloud`
   - Port: `8883`
   - Use TLS: ✅
   - TLS Configuration: criar nova com "Verifique o certificado do servidor" marcado e SEM certificados de cliente
   - Aba Security: usuário e senha acima
5. **Deploy**

### 3. Rodar simulador apontando pro HiveMQ

```bash
python simulador.py \
  --host 30da79e546744d5683a926238027d780.s1.eu.hivemq.cloud \
  --port 8883 \
  --tls \
  --user kleber \
  --password Nodered12345678 \
  --client-id simulador-hivemq
```

> O `--client-id` precisa ser diferente do simulador rodando no Cenário A (padrão `simulador-casa`). Conexões MQTT com mesmo Client ID se derrubam mutuamente.

### 4. Acessar o dashboard do FlowFuse

A URL é fornecida pela própria página da instance no FlowFuse, com sufixo `/dashboard`.

---

## Configurações do simulador

No topo do arquivo `simulador.py` há um bloco de configurações editáveis:

```python
# Intervalo entre publicações periódicas (segundos)
INTERVALO_PUBLICACAO = 1

# Range de tempo (min, max) entre eventos aleatórios automáticos
INTERVALO_EVENTOS_ALEATORIOS = (25, 70)

# Dispositivos excluídos da aleatoriedade
DISPOSITIVOS_ESTAVEIS = {"Geladeira", "Carregador celular"}
```

Os valores podem também ser sobrescritos via linha de comando (`--intervalo`, etc).

---

## Comandos via CLI (sem dashboard)

Pra controlar dispositivos diretamente pelo broker:

```bash
# Ligar luminária de teto da sala em 80% de brilho
mosquitto_pub -h localhost -t "casa/sala/lampada/lamp01/cmd" -m '{"acao":"ON","brilho":80}'

# Ligar microondas
mosquitto_pub -h localhost -t "casa/cozinha/tomada/tom02/cmd" -m "ON"

# Toggle do ar-condicionado
mosquitto_pub -h localhost -t "casa/quarto/tomada/tom01/cmd" -m "TOGGLE"

# Assinar tudo da casa pra ver mensagens chegando
mosquitto_sub -h localhost -t "casa/#" -v
```

---

## Estrutura do repositório

```
mqtt-iot-projeto/
├── README.md              # este arquivo (setup + arquitetura)
├── simulador.py           # simulador de 16 dispositivos IoT
├── mosquitto.conf         # configuração do broker local
└── flow.json              # export do fluxo Node-RED
```

---

## Tecnologias usadas

| Componente | Descrição |
|---|---|
| **MQTT** | Protocolo de mensageria leve, padrão de IoT |
| **Eclipse Mosquitto** | Broker MQTT open-source (uso local) |
| **HiveMQ Cloud** | Broker MQTT como serviço, plano gratuito |
| **Node-RED** | Orquestração visual de fluxos |
| **FlowFuse Cloud** | Node-RED como serviço |
| **Dashboard 2 (FlowFuse)** | Paleta moderna de widgets pra dashboards |
| **Python 3 + paho-mqtt** | Simulador dos dispositivos |

---

## Troubleshooting

| Sintoma | Causa provável | Solução |
|---|---|---|
| `mqtt in disconnected` no Node-RED | Broker não está rodando | Confere se Mosquitto está ativo no Terminal 1 |
| `Connection refused: not authorised` | Usuário/senha errados no HiveMQ | Confere credenciais em Access Management |
| `SSL handshake failed` | TLS não marcado no nó MQTT | Marca "Use TLS" e cria TLS Configuration |
| `port 1883 already in use` (Windows) | Serviço Mosquitto rodando como Service | `net stop mosquitto` em PowerShell admin |
| Switches sincronizam entre cômodos | Nomes duplicados no Dashboard 2 | Dá nomes únicos no campo `Name` de cada switch |
| Chart com 16 linhas em vez de 4 | `msg.topic` não foi normalizado | Setar `msg.topic = nomeBonito` na função do chart |
| Dispositivos não respondem a comandos | `mqtt out` com topic preenchido | Deixa o campo Topic vazio (usa `msg.topic` da mensagem) |
| FlowFuse erro 422 ao iniciar instance | Slug do time muito longo (>63 chars) | Renomear time pra slug curto (ex: `casa-iot`) |