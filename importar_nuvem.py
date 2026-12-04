#!/usr/bin/env python3
"""Preenche com o histórico da nuvem da Tuya os períodos em que o coletor local ficou parado.

A nuvem só guarda cerca de 24 h e registra um evento quando o valor muda (não a cada minuto).
As linhas importadas levam origem "nuvem", nunca substituem uma leitura local (uma leitura local
a menos de 2 min do evento faz o evento ser descartado) e o dashboard avisa quando usa esses dados.

Credenciais (do projeto em iot.tuya.com; nunca versione):
  - arquivo tinytuya.json nesta pasta (formato do `tinytuya wizard`), ou
  - variáveis TUYA_API_KEY, TUYA_API_SECRET e TUYA_REGION (us, eu, cn ou in).

Uso:
    python3 importar_nuvem.py            # SIMULAÇÃO: mostra o que seria importado, não grava
    python3 importar_nuvem.py --gravar   # grava no readings.csv local e, se INGEST_URL e
                                         # INGEST_TOKEN estiverem definidos, envia ao servidor
    --horas N                            # janela consultada (padrão 48; a nuvem guarda ~24)
"""
import bisect
import collections
import csv
import datetime as dt
import json
import os
import pathlib
import statistics
import sys

import tinytuya

import collect  # reaproveita o envio ao servidor
import server   # reaproveita a mesclagem ordenada do CSV

BASE = pathlib.Path(__file__).resolve().parent
CONFIG = json.loads((BASE / "config.json").read_text(encoding="utf-8"))
CSV_PATH = BASE / "readings.csv"
PROXIMIDADE_S = 120
CODIGOS = {"cur_power": ("power_w", "power"), "cur_voltage": ("voltage_v", "voltage"), "cur_current": ("current_a", "current")}
PADRAO_ESCALA = {"power": 10, "voltage": 10, "current": 1000}


def credenciais():
    arq = BASE / "tinytuya.json"
    if arq.exists():
        c = json.loads(arq.read_text(encoding="utf-8"))
        return c["apiKey"], c["apiSecret"], c["apiRegion"]
    try:
        return os.environ["TUYA_API_KEY"], os.environ["TUYA_API_SECRET"], os.environ["TUYA_REGION"]
    except KeyError:
        sys.exit("Faltam credenciais: crie tinytuya.json ou defina TUYA_API_KEY, TUYA_API_SECRET e TUYA_REGION.")


def leituras_locais():
    """timestamps (epoch s, ordenados) das leituras locais, por tomada."""
    por_tomada = collections.defaultdict(list)
    if CSV_PATH.exists():
        with CSV_PATH.open(newline="", encoding="utf-8") as f:
            for r in csv.reader(f):
                if len(r) >= 2 and r[0] != "timestamp" and (len(r) < 7 or r[6] != "nuvem"):
                    por_tomada[r[1]].append(dt.datetime.fromisoformat(r[0]).timestamp())
    return {k: sorted(v) for k, v in por_tomada.items()}


def perto(lista, t):
    i = bisect.bisect_left(lista, t)
    return any(0 <= j < len(lista) and abs(lista[j] - t) <= PROXIMIDADE_S for j in (i - 1, i))


def linhas_da_nuvem(nuvem, dev, ini_ms, fim_ms, escala):
    """Eventos da nuvem -> linhas no formato do CSV. Uma linha por evento de potência, com a
    última tensão e corrente conhecidas. Também devolve pares (hora, potência) para conferir a escala."""
    resp = nuvem.getdevicelog(dev["id"], start=ini_ms, end=fim_ms, evtype="7", size=0, max_fetches=100)
    if not isinstance(resp, dict) or "result" not in resp:
        info = resp if isinstance(resp, dict) else {}
        print(f"  {dev['name']}: sem resposta útil (código {info.get('code', '?')}: {info.get('msg') or info.get('Error') or resp})")
        return []
    eventos = sorted(
        (int(l["event_time"]), l["code"], l["value"]) for l in resp["result"].get("logs") or [] if l.get("code") in CODIGOS
    )
    estado = {"voltage_v": "", "current_a": ""}
    linhas = []
    for ms, codigo, valor in eventos:
        campo, chave = CODIGOS[codigo]
        try:
            v = round(float(valor) / escala.get(chave, PADRAO_ESCALA[chave]), 3)
        except (TypeError, ValueError):
            continue
        if campo != "power_w":
            estado[campo] = v
            continue
        ts = dt.datetime.fromtimestamp(ms / 1000).replace(microsecond=0).isoformat()
        linhas.append([ts, dev["name"], 1, v, estado["voltage_v"], estado["current_a"], "nuvem"])
    return linhas


def main():
    gravar = "--gravar" in sys.argv
    horas = float(sys.argv[sys.argv.index("--horas") + 1]) if "--horas" in sys.argv else 48
    chave, segredo, regiao = credenciais()
    agora = dt.datetime.now()
    ini_ms = int((agora - dt.timedelta(hours=horas)).timestamp() * 1000)
    fim_ms = int(agora.timestamp() * 1000)
    nuvem = tinytuya.Cloud(apiRegion=regiao, apiKey=chave, apiSecret=segredo)
    locais = leituras_locais()
    escala = CONFIG.get("scale", {})

    a_gravar = []
    for dev in CONFIG["devices"]:
        todas = linhas_da_nuvem(nuvem, dev, ini_ms, fim_ms, escala)
        proprias = locais.get(dev["name"], [])
        novas = [r for r in todas if not perto(proprias, dt.datetime.fromisoformat(r[0]).timestamp())]
        descartadas = len(todas) - len(novas)
        horas_novas = sorted({r[0][:13] for r in novas})
        print(f"{dev['name']}: {len(todas)} eventos de potência na nuvem; {len(novas)} novos"
              f" ({descartadas} descartados por já haver leitura local); {len(horas_novas)} hora(s) preenchida(s)")
        if novas:
            print(f"  de {novas[0][0]} até {novas[-1][0]}; potência {min(r[3] for r in novas):g}-{max(r[3] for r in novas):g} W")
        a_gravar += novas

    if not gravar:
        print(f"\nSIMULAÇÃO: nada foi gravado. {len(a_gravar)} linhas seriam importadas. Confira as faixas de potência acima"
              " (valores absurdos indicam escala errada em config.json) e rode de novo com --gravar.")
        return
    if not a_gravar:
        print("\nNada a importar.")
        return
    server.merge_rows(a_gravar, CSV_PATH)
    print(f"\n{len(a_gravar)} linhas gravadas em readings.csv.")
    if collect.INGEST_URL and collect.INGEST_TOKEN:
        for i in range(0, len(a_gravar), collect.CHUNK):
            collect.post_rows([collect.to_json_row(r) for r in a_gravar[i : i + collect.CHUNK]])
        print("Enviadas também ao servidor.")
    else:
        print("INGEST_URL/INGEST_TOKEN não definidos: o servidor online NÃO recebeu essas linhas.")


if __name__ == "__main__":
    main()
