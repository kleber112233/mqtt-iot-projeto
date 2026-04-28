#!/usr/bin/env python3
"""
Simulador de Casa Inteligente - 16 Dispositivos via MQTT
========================================================

Simula 4 comodos, cada um com:
  - 2 lampadas (luminaria de teto + luminaria pontual)
  - 2 tomadas inteligentes, cada uma com um dispositivo conectado

Total: 16 atuadores que publicam status periodico e respondem a comandos.

Estrutura de topicos:
  casa/<comodo>/<tipo>/<id>/status   <- publicado pelo dispositivo (retain=true)
  casa/<comodo>/<tipo>/<id>/cmd      <- recebido pelo dispositivo

Como rodar:
  pip install paho-mqtt
  python simulador.py                                          # padrao: localhost:1883
  python simulador.py --host SEU_HOST.hivemq.cloud --port 8883 \
      --tls --user nodered --password SUA_SENHA
"""

import argparse
import json
import random
import ssl
import threading
import time
from datetime import datetime, timezone

import paho.mqtt.client as mqtt


# ===================================================================
# CONFIGURACOES GLOBAIS - ajuste aqui
# ===================================================================
# Intervalo (em segundos) entre publicacoes periodicas de status de cada
# dispositivo. Valores menores = dashboard mais "live" (gauge/chart vibram
# mais), porem gera mais trafego no broker.

INTERVALO_PUBLICACAO = 1

# Intervalo (em segundos) entre eventos automaticos aleatorios
# (tomadas ligando/desligando sozinhas, simulando uso natural).
# Tupla (minimo, maximo) - cada evento espera tempo aleatorio nesse range.
INTERVALO_EVENTOS_ALEATORIOS = (25, 70)
# ===================================================================


# -------------------------------------------------------------------
# Definicao da casa: 4 comodos, 4 dispositivos cada (16 no total)
# -------------------------------------------------------------------
CASA = {
    "sala": {
        "lampadas": [
            {"id": "lamp01", "descricao": "Luminaria de teto", "potencia_w": 12},
            {"id": "lamp02", "descricao": "Abajur lateral",    "potencia_w": 8},
        ],
        "tomadas": [
            {"id": "tom01", "dispositivo": "TV 4K",      "potencia_nominal_w": 90},
            {"id": "tom02", "dispositivo": "Ventilador", "potencia_nominal_w": 60},
        ],
    },
    "quarto": {
        "lampadas": [
            {"id": "lamp01", "descricao": "Luminaria de teto", "potencia_w": 12},
            {"id": "lamp02", "descricao": "Abajur cabeceira",  "potencia_w": 6},
        ],
        "tomadas": [
            {"id": "tom01", "dispositivo": "Ar-condicionado",    "potencia_nominal_w": 1500},
            {"id": "tom02", "dispositivo": "Carregador celular", "potencia_nominal_w": 10},
        ],
    },
    "cozinha": {
        "lampadas": [
            {"id": "lamp01", "descricao": "Luminaria de teto",  "potencia_w": 15},
            {"id": "lamp02", "descricao": "Foco sob armario",   "potencia_w": 5},
        ],
        "tomadas": [
            {"id": "tom01", "dispositivo": "Geladeira",  "potencia_nominal_w": 150},
            {"id": "tom02", "dispositivo": "Microondas", "potencia_nominal_w": 1200},
        ],
    },
    "escritorio": {
        "lampadas": [
            {"id": "lamp01", "descricao": "Luminaria de teto", "potencia_w": 14},
            {"id": "lamp02", "descricao": "Luminaria de mesa", "potencia_w": 7},
        ],
        "tomadas": [
            {"id": "tom01", "dispositivo": "Desktop PC", "potencia_nominal_w": 250},
            {"id": "tom02", "dispositivo": "Monitor 27", "potencia_nominal_w": 35},
        ],
    },
}


# -------------------------------------------------------------------
# Estado em memoria (compartilhado entre threads)
# -------------------------------------------------------------------
estados = {}  # chave: (comodo, tipo, id) -> dict


def init_estados():
    for comodo, equipamentos in CASA.items():
        for lamp in equipamentos["lampadas"]:
            estados[(comodo, "lampada", lamp["id"])] = {
                "estado": "OFF",
                "brilho": 0,
                "consumo_w": 0.0,
                "potencia_max_w": lamp["potencia_w"],
                "descricao": lamp["descricao"],
            }
        for tom in equipamentos["tomadas"]:
            # Geladeira ja comeca ligada (eletrodomestico continuo)
            on = tom["dispositivo"] == "Geladeira"
            estados[(comodo, "tomada", tom["id"])] = {
                "estado": "ON" if on else "OFF",
                "dispositivo": tom["dispositivo"],
                "consumo_w": tom["potencia_nominal_w"] * 0.95 if on else 0.0,
                "tensao_v": 220.0,
                "corrente_a": 0.0,
                "potencia_nominal_w": tom["potencia_nominal_w"],
            }


def topico_status(comodo, tipo, did):
    return f"casa/{comodo}/{tipo}/{did}/status"


# -------------------------------------------------------------------
# Publicacao de status (com variacao realista)
# -------------------------------------------------------------------
def publicar_status(client, comodo, tipo, did):
    e = estados[(comodo, tipo, did)]

    if tipo == "lampada":
        if e["estado"] == "ON":
            base = e["potencia_max_w"] * (e["brilho"] / 100.0)
            e["consumo_w"] = round(base * random.uniform(0.98, 1.02), 2)
        else:
            e["consumo_w"] = 0.0

    elif tipo == "tomada":
        if e["estado"] == "ON":
            nominal = e["potencia_nominal_w"]
            disp = e["dispositivo"]
            # Perfis de consumo diferentes por tipo de aparelho
            if disp == "Geladeira":
                # ciclo do compressor pulsa entre 60% e 110% da nominal
                e["consumo_w"] = round(nominal * random.uniform(0.6, 1.1), 2)
            elif disp == "Microondas":
                e["consumo_w"] = round(nominal * random.uniform(0.95, 1.0), 2)
            elif disp == "Ar-condicionado":
                e["consumo_w"] = round(nominal * random.uniform(0.7, 1.0), 2)
            elif disp == "Carregador celular":
                e["consumo_w"] = round(nominal * random.uniform(0.2, 1.0), 2)
            else:
                e["consumo_w"] = round(nominal * random.uniform(0.9, 1.05), 2)
            e["tensao_v"] = round(random.uniform(217, 223), 1)
            e["corrente_a"] = round(e["consumo_w"] / e["tensao_v"], 3)
        else:
            e["consumo_w"] = 0.0
            e["corrente_a"] = 0.0

    # Monta payload limpo (oculta campos internos)
    ocultos = {"potencia_max_w", "potencia_nominal_w"}
    payload = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "comodo": comodo,
        "tipo": tipo,
        "id": did,
        **{k: v for k, v in e.items() if k not in ocultos},
    }

    client.publish(
        topico_status(comodo, tipo, did),
        json.dumps(payload),
        qos=1,
        retain=True,
    )


# -------------------------------------------------------------------
# Tratamento de comandos recebidos
# -------------------------------------------------------------------
def on_message(client, userdata, msg):
    # Topico esperado: casa/<comodo>/<tipo>/<id>/cmd
    partes = msg.topic.split("/")
    if len(partes) != 5 or partes[0] != "casa" or partes[4] != "cmd":
        return
    _, comodo, tipo, did, _ = partes

    chave = (comodo, tipo, did)
    if chave not in estados:
        print(f"[WARN] cmd para dispositivo desconhecido: {msg.topic}")
        return

    raw = msg.payload.decode("utf-8").strip()
    try:
        cmd = json.loads(raw)
        if not isinstance(cmd, dict):
            cmd = {"acao": str(cmd).upper()}
    except json.JSONDecodeError:
        # aceita payload simples "ON" / "OFF" / "TOGGLE"
        cmd = {"acao": raw.upper()}

    print(f"[CMD] {msg.topic} <- {cmd}")

    e = estados[chave]
    acao = cmd.get("acao", "").upper()

    if acao == "ON":
        e["estado"] = "ON"
        if tipo == "lampada" and e["brilho"] == 0:
            e["brilho"] = 100
    elif acao == "OFF":
        e["estado"] = "OFF"
        if tipo == "lampada":
            e["brilho"] = 0
    elif acao == "TOGGLE":
        e["estado"] = "OFF" if e["estado"] == "ON" else "ON"
        if tipo == "lampada":
            e["brilho"] = 100 if e["estado"] == "ON" else 0

    # Lampadas tambem aceitam ajuste de brilho
    if tipo == "lampada" and "brilho" in cmd:
        try:
            b = max(0, min(100, int(cmd["brilho"])))
            e["brilho"] = b
            e["estado"] = "ON" if b > 0 else "OFF"
        except (TypeError, ValueError):
            pass

    publicar_status(client, comodo, tipo, did)


def on_connect(client, userdata, flags, reason_code, properties=None):
    if reason_code == 0:
        print(f"[OK] Conectado ao broker")
        client.subscribe("casa/+/+/+/cmd", qos=1)
        print(f"[OK] Subscrito em casa/+/+/+/cmd (escutando comandos)")
        # Publica estado inicial (retain=true) de todos
        for (comodo, tipo, did) in estados:
            publicar_status(client, comodo, tipo, did)
        print(f"[OK] Estado inicial publicado para os 16 dispositivos")
    else:
        print(f"[ERRO] Falha ao conectar, codigo {reason_code}")


# -------------------------------------------------------------------
# Loops de simulacao em threads separadas
# -------------------------------------------------------------------
def loop_status_periodico(client, intervalo):
    """Publica status de todos os dispositivos a cada N segundos."""
    while True:
        time.sleep(intervalo)
        for chave in list(estados.keys()):
            publicar_status(client, *chave)


# Dispositivos que ficam estaveis por longos periodos (excluidos da aleatoriedade).
# A geladeira fica sempre ligada; o carregador fica plugado por muito tempo.
DISPOSITIVOS_ESTAVEIS = {"Geladeira", "Carregador celular"}


def loop_eventos_aleatorios(client):
    """Simula uso natural: tomadas ligando/desligando sozinhas (exceto dispositivos estaveis)."""
    while True:
        time.sleep(random.uniform(*INTERVALO_EVENTOS_ALEATORIOS))
        candidatos = [
            k for k in estados
            if k[1] == "tomada"
            and estados[k]["dispositivo"] not in DISPOSITIVOS_ESTAVEIS
        ]
        if candidatos and random.random() < 0.4:
            chave = random.choice(candidatos)
            e = estados[chave]
            novo = "OFF" if e["estado"] == "ON" else "ON"
            e["estado"] = novo
            print(f"[AUTO] {chave[0]}/{chave[1]}/{chave[2]} -> {novo}")
            publicar_status(client, *chave)


# -------------------------------------------------------------------
# Main
# -------------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser(description="Simulador casa inteligente MQTT")
    parser.add_argument("--host", default="localhost", help="Host do broker MQTT")
    parser.add_argument("--port", type=int, default=1883, help="Porta do broker")
    parser.add_argument("--user", default=None, help="Usuario (se broker exigir auth)")
    parser.add_argument("--password", default=None, help="Senha")
    parser.add_argument("--tls", action="store_true", help="Conectar com TLS (HiveMQ Cloud)")
    parser.add_argument("--intervalo", type=int, default=INTERVALO_PUBLICACAO,
                        help=f"Segundos entre publicacoes periodicas de status (padrao: {INTERVALO_PUBLICACAO}s)")
    parser.add_argument("--client-id", default="simulador-casa", help="MQTT client ID")
    args = parser.parse_args()

    init_estados()

    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2,
        client_id=args.client_id,
    )

    if args.user:
        client.username_pw_set(args.user, args.password)

    if args.tls:
        client.tls_set(cert_reqs=ssl.CERT_REQUIRED, tls_version=ssl.PROTOCOL_TLS_CLIENT)

    client.on_connect = on_connect
    client.on_message = on_message

    print(f"[..] Conectando em {args.host}:{args.port} (tls={args.tls})...")
    client.connect(args.host, args.port, keepalive=60)

    # Threads de simulacao
    t1 = threading.Thread(target=loop_status_periodico,
                          args=(client, args.intervalo), daemon=True)
    t2 = threading.Thread(target=loop_eventos_aleatorios,
                          args=(client,), daemon=True)
    t1.start()
    t2.start()

    print(f"[..] Simulando {len(estados)} dispositivos a cada {args.intervalo}s. Ctrl+C para parar.\n")
    try:
        client.loop_forever()
    except KeyboardInterrupt:
        print("\n[..] Encerrando...")
        client.disconnect()


if __name__ == "__main__":
    main()