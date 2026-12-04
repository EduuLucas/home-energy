#!/usr/bin/env python3
"""Serve o dashboard e uma API que devolve só as leituras de uma janela de tempo.

Uso:
    python3 server.py            # abre em http://localhost:8000

Endpoints:
    GET  /api/readings?minutes=5  -> CSV com cabeçalho e só as leituras dos
                                     últimos N minutos (padrão 5, máximo 7 dias)
    POST /api/ingest              -> recebe leituras do coletor (só se INGEST_TOKEN
                                     estiver definido; exige "Authorization: Bearer <token>")

Variáveis de ambiente: PORT (8000), HOST (127.0.0.1), DATA_DIR (pasta do
readings.csv; padrão: a do script), INGEST_TOKEN.

O arquivo é lido de trás para frente, então o custo depende da janela pedida
e não do tamanho total do readings.csv.
"""
import csv
import datetime as dt
import hmac
import io
import json
import os
import pathlib
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

BASE = pathlib.Path(__file__).resolve().parent
DATA_DIR = pathlib.Path(os.environ.get("DATA_DIR", BASE))
CSV_PATH = DATA_DIR / "readings.csv"
DEVICES_PATH = DATA_DIR / "devices.json"
CONFIG_PATH = BASE / "config.json"  # só existe na máquina do coletor
INGEST_TOKEN = os.environ.get("INGEST_TOKEN", "")
MAX_BODY = 1024 * 1024
MAX_ROWS = 2000
WRITE_LOCK = threading.Lock()
HEADER = b"timestamp,device,online,power_w,voltage_v,current_a,origem"  # origem: vazio = coletor local; "nuvem" = histórico da Tuya
DEFAULT_MINUTES = 5
MAX_MINUTES = 7 * 24 * 60
PORT = int(os.environ.get("PORT", 8000))
HOST = os.environ.get("HOST", "127.0.0.1")
BLOCK = 64 * 1024


def _scan(raw_lines, rows, cutoff):
    """Percorre linhas do fim para o começo. Devolve True ao chegar no corte ou no cabeçalho."""
    for raw in reversed(raw_lines):
        line = raw.decode("utf-8", "replace").strip()
        if not line:
            continue
        if line.startswith("timestamp"):
            return True
        if line.split(",", 1)[0] < cutoff:
            return True
        rows.append(line)
    return False


def read_window(minutes):
    """Linhas de dados (sem cabeçalho) dos últimos `minutes`, em ordem crescente."""
    cutoff = (dt.datetime.now() - dt.timedelta(minutes=minutes)).replace(microsecond=0).isoformat()
    rows = []
    if not CSV_PATH.exists():
        return rows
    with CSV_PATH.open("rb") as f:
        pos = f.seek(0, os.SEEK_END)
        buf = b""
        done = False
        while pos > 0 and not done:
            size = min(BLOCK, pos)
            pos -= size
            f.seek(pos)
            buf = f.read(size) + buf
            lines = buf.split(b"\n")
            buf = lines[0]  # início pode ser uma linha cortada: guarda para o próximo bloco
            done = _scan(lines[1:], rows, cutoff)
        if not done:
            _scan([buf], rows, cutoff)
    rows.reverse()
    return rows


def device_names():
    """Nomes das tomadas, na ordem fixa que define a cor de cada uma.

    Com config.json (máquina do coletor) vale a ordem dele. No servidor, que não tem esse arquivo,
    a lista vem do devices.json, mantido pelo /api/ingest (ou montado uma vez a partir do CSV).
    """
    if CONFIG_PATH.exists():
        return [d["name"] for d in json.loads(CONFIG_PATH.read_text(encoding="utf-8"))["devices"]]
    if DEVICES_PATH.exists():
        return json.loads(DEVICES_PATH.read_text(encoding="utf-8"))
    names = []
    if CSV_PATH.exists():
        with CSV_PATH.open(newline="", encoding="utf-8") as f:
            for row in csv.reader(f):
                if len(row) > 1 and row[0] != "timestamp" and row[1] not in names:
                    names.append(row[1])
    return names


def validate_rows(payload):
    """Confere as linhas recebidas. Devolve (linhas, erro)."""
    rows = payload.get("rows") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or not rows or len(rows) > MAX_ROWS:
        return None, f"envie de 1 a {MAX_ROWS} linhas em 'rows'"
    clean = []
    for r in rows:
        if not isinstance(r, list) or len(r) not in (6, 7):
            return None, "cada linha tem 6 campos (timestamp, device, online, power_w, voltage_v, current_a) e, opcional, origem"
        ts, name, online, *medidas = r
        origem = medidas.pop() if len(medidas) == 4 else ""
        if origem not in ("", "nuvem"):
            return None, "origem deve ser vazia ou 'nuvem'"
        try:
            dt.datetime.fromisoformat(ts)
        except (TypeError, ValueError):
            return None, "timestamp inválido"
        if not isinstance(name, str) or not name.strip() or len(name) > 100 or any(c in name for c in "\r\n"):
            return None, "nome de tomada inválido"
        if online not in (0, 1):
            return None, "online deve ser 0 ou 1"
        for m in medidas:
            if m not in ("", None) and (isinstance(m, bool) or not isinstance(m, (int, float))):
                return None, "medidas devem ser número ou vazio"
        clean.append([ts, name.strip(), online] + ["" if m is None else m for m in medidas] + [origem])
    return clean, None


def merge_rows(rows, path=None):
    """Junta linhas ao CSV mantendo tudo em ordem de tempo e sem repetir (timestamp, tomada, origem).

    O servidor lê o arquivo de trás para a frente e depende dessa ordem; por isso histórico
    (que chega "do passado") reescreve o arquivo inteiro, de forma atômica.
    """
    path = path or CSV_PATH
    todas = {}
    if path.exists():
        with path.open(newline="", encoding="utf-8") as f:
            for r in csv.reader(f):
                if len(r) >= 2 and r[0] != "timestamp":
                    r = (r + [""] * 7)[:7]
                    todas[(r[0], r[1], r[6])] = r
    for r in rows:
        r = [str(c) for c in r]
        todas[(r[0], r[1], r[6])] = r
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(HEADER.decode().split(","))
        w.writerows(sorted(todas.values(), key=lambda r: (r[0], r[1], r[6])))
    tmp.replace(path)


def append_rows(rows):
    with WRITE_LOCK:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        if any(r[6] == "nuvem" for r in rows):
            merge_rows(rows)
        else:
            novo = not CSV_PATH.exists()
            with CSV_PATH.open("a", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                if novo:
                    w.writerow(HEADER.decode().split(","))
                w.writerows(rows)
        known = device_names()
        extra = [n for n in dict.fromkeys(r[1] for r in rows) if n not in known]
        if extra and not CONFIG_PATH.exists():
            DEVICES_PATH.write_text(json.dumps(known + extra, ensure_ascii=False), encoding="utf-8")


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(BASE), **kwargs)

    def _send(self, body, content_type, status=200):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/api/devices":
            # Só os nomes, na ordem do config.json (define a cor fixa de cada tomada).
            return self._send(json.dumps(device_names(), ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
        if url.path != "/api/readings":
            # Só a página é servida: config.json e snapshot.json têm as chaves das tomadas.
            if url.path not in ("/", "/index.html"):
                return self._send(b"not found", "text/plain", 404)
            return super().do_GET()

        raw = parse_qs(url.query).get("minutes", [str(DEFAULT_MINUTES)])[0]
        try:
            minutes = int(float(raw))
        except ValueError:
            minutes = DEFAULT_MINUTES
        minutes = max(1, min(minutes, MAX_MINUTES))

        rows = read_window(minutes)
        body = b"\n".join([HEADER] + [r.encode("utf-8") for r in rows]) + b"\n"
        self._send(body, "text/csv; charset=utf-8")

    def do_POST(self):
        if urlparse(self.path).path != "/api/ingest":
            return self._send(b"not found", "text/plain", 404)
        if not INGEST_TOKEN:
            return self._send(b"ingest desativado", "text/plain", 503)
        enviado = self.headers.get("Authorization", "")
        if not hmac.compare_digest(enviado.encode(), f"Bearer {INGEST_TOKEN}".encode()):
            return self._send(b"nao autorizado", "text/plain", 401)
        try:
            tamanho = int(self.headers.get("Content-Length", ""))
        except ValueError:
            return self._send(b"length required", "text/plain", 411)
        if tamanho > MAX_BODY:
            return self._send(b"payload grande demais", "text/plain", 413)
        try:
            rows, erro = validate_rows(json.loads(self.rfile.read(tamanho)))
        except ValueError:
            rows, erro = None, "JSON inválido"
        if erro:
            return self._send(json.dumps({"erro": erro}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", 400)
        append_rows(rows)
        self._send(json.dumps({"gravadas": len(rows)}).encode(), "application/json")

    def log_message(self, fmt, *args):
        pass  # sem log de cada requisição a cada 5 segundos


if __name__ == "__main__":
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"Dashboard em http://{HOST}:{PORT}  (Ctrl+C para parar)", flush=True)
    server.serve_forever()
