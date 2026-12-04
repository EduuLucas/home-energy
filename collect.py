#!/usr/bin/env python3
"""Lê potência, tensão e corrente das tomadas Tuya pela rede local
e grava uma linha por leitura em readings.csv.

Uso:
    pip install tinytuya
    python3 collect.py            # roda em loop (INTERVAL segundos)
    python3 collect.py --once     # uma leitura só, para testar
    python3 collect.py --push-history   # envia o readings.csv inteiro ao servidor (uma vez)

Para também enviar as leituras ao dashboard online, defina:
    INGEST_URL=https://energy.dudxs.dev/api/ingest
    INGEST_TOKEN=<o mesmo token do servidor>
O que não conseguir enviar (servidor fora do ar, sem internet) fica em pending.json e vai na próxima rodada.
"""
import csv
import datetime as dt
import json
import os
import pathlib
import sys
import time
import urllib.error
import urllib.request

import tinytuya

BASE = pathlib.Path(__file__).resolve().parent
CONFIG = json.loads((BASE / "config.json").read_text(encoding="utf-8"))
CSV_PATH = BASE / "readings.csv"
PENDING_PATH = BASE / "pending.json"
INGEST_URL = os.environ.get("INGEST_URL", "")
INGEST_TOKEN = os.environ.get("INGEST_TOKEN", "")
CHUNK = 500
MAX_PENDING = 50_000  # ~ 1 mês de 2 tomadas a cada 60 s; passando disso descarta as mais antigas
FIELDS = ["timestamp", "device", "online", "power_w", "voltage_v", "current_a", "origem"]


def ensure_header():
    if not CSV_PATH.exists():
        with CSV_PATH.open("w", newline="", encoding="utf-8") as f:
            csv.writer(f).writerow(FIELDS)


def scaled(dps, key, divisor):
    """Lê um DP numérico e converte para a unidade real."""
    if key is None or str(key) not in dps:
        return None
    value = dps[str(key)]
    return round(float(value) / divisor, 3) if value is not None else None


def read_device(dev, dp, scale):
    outlet = tinytuya.OutletDevice(dev["id"], dev["ip"], dev["key"], version=dev.get("version", 3.3))
    outlet.set_socketTimeout(CONFIG.get("timeout", 5))
    status = outlet.status()
    if not status or "dps" not in status:
        raise RuntimeError(status.get("Error", "resposta inválida") if status else "sem resposta")
    dps = status["dps"]
    return {
        "power_w": scaled(dps, dp.get("power"), scale.get("power", 10)),
        "voltage_v": scaled(dps, dp.get("voltage"), scale.get("voltage", 10)),
        "current_a": scaled(dps, dp.get("current"), scale.get("current", 1000)),
    }


def post_rows(rows):
    """Envia um lote ao servidor. Levanta exceção se não for aceito."""
    req = urllib.request.Request(
        INGEST_URL,
        data=json.dumps({"rows": rows}).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {INGEST_TOKEN}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        resp.read()


def to_json_row(row):
    """CSV/lista -> linha do envio (números de verdade, vazio continua vazio)."""
    ts, name, online, *medidas = (list(row) + [""] * 7)[:7]
    origem = medidas.pop()
    return [ts, name, int(online)] + [float(m) if m not in ("", None) else "" for m in medidas] + [origem]


def push_pending(new_rows):
    """Junta as leituras novas às que ficaram pendentes e tenta enviar tudo, em ordem."""
    if not INGEST_URL or not INGEST_TOKEN:
        return
    pending = json.loads(PENDING_PATH.read_text(encoding="utf-8")) if PENDING_PATH.exists() else []
    pending = (pending + [to_json_row(r) for r in new_rows])[-MAX_PENDING:]
    try:
        while pending:
            post_rows(pending[:CHUNK])
            pending = pending[CHUNK:]
    except (urllib.error.URLError, OSError) as exc:
        print(f"envio adiado ({len(pending)} leituras na fila): {exc}", file=sys.stderr)
    if pending:
        PENDING_PATH.write_text(json.dumps(pending), encoding="utf-8")
    elif PENDING_PATH.exists():
        PENDING_PATH.unlink()


def push_history():
    """Manda o readings.csv inteiro ao servidor (use uma vez, com o servidor ainda vazio)."""
    if not INGEST_URL or not INGEST_TOKEN:
        sys.exit("Defina INGEST_URL e INGEST_TOKEN.")
    with CSV_PATH.open(newline="", encoding="utf-8") as f:
        rows = [to_json_row(r) for r in csv.reader(f) if r and r[0] != "timestamp"]
    for i in range(0, len(rows), CHUNK):
        post_rows(rows[i : i + CHUNK])
        print(f"enviadas {min(i + CHUNK, len(rows))}/{len(rows)}")


def collect_once():
    now = dt.datetime.now().replace(microsecond=0).isoformat()
    dp = CONFIG["dp"]
    scale = CONFIG.get("scale", {})
    rows = []
    for dev in CONFIG["devices"]:
        try:
            values = read_device(dev, dp, scale)
            row = [now, dev["name"], 1, values["power_w"], values["voltage_v"], values["current_a"]]
        except Exception as exc:  # tomada offline ou chave errada
            print(f"[{now}] {dev['name']}: erro: {exc}", file=sys.stderr)
            row = [now, dev["name"], 0, "", "", ""]
        rows.append(row)
    with CSV_PATH.open("a", newline="", encoding="utf-8") as f:
        csv.writer(f).writerows(rows)
    print(now, "gravado:", len(rows), "dispositivo(s)")
    push_pending(rows)


def main():
    ensure_header()
    if "--push-history" in sys.argv:
        push_history()
        return
    if "--once" in sys.argv:
        collect_once()
        return
    interval = CONFIG.get("interval", 60)
    while True:
        collect_once()
        time.sleep(interval)


if __name__ == "__main__":
    main()
