# Consumo das tomadas Tuya

## 1. Instalar

```bash
cd /Users/dudxs/energia-tomadas
pip3 install tinytuya
```

## 2. Obter ID e chave local de cada tomada

```bash
python3 -m tinytuya wizard
```

O wizard pede a API Key e o API Secret de um projeto Tuya IoT (iot.tuya.com) vinculado à sua conta Smart Life, e grava `snapshot.json` com o `id` e a `key` (chave local) de cada tomada.

Para descobrir o IP de cada uma, rode `python3 -m tinytuya scan` (ou veja no roteador). Reserve IPs fixos no DHCP para elas.

Preencha `config.json`. Não versione esse arquivo: ele tem as chaves.

## 3. Descobrir os códigos de medição (DP)

```bash
python3 -m tinytuya monitor -h     # veja as opções de leitura de DPS
```

Ou, em Python:

```python
import tinytuya, json
d = tinytuya.OutletDevice("<ID>", "<IP>", "<KEY>", version=3.3)
print(json.dumps(d.status(), indent=2))
```

Procure as chaves de potência, tensão e corrente no JSON de `dps`. Os valores padrão do `config.json` são `19` (potência, 0,1 W), `20` (tensão, 0,1 V) e `18` (corrente, mA). Se algum modelo usar outros números, ajuste em `dp` e `scale`. Uma tomada sem medição não terá esses campos e aparecerá com potência vazia.

## 4. Coletar

```bash
python3 collect.py --once     # teste: uma leitura
python3 collect.py            # loop, uma leitura a cada `interval` segundos
```

As leituras vão para `readings.csv`. Para rodar sempre, use `nohup python3 collect.py &` ou um agendamento do macOS (launchd).

## 5. Ver o dashboard

```bash
python3 server.py
```

Abra http://localhost:8000 no navegador. O dashboard atualiza a cada 5 segundos.

Por padrão mostra só os últimos 5 minutos. Os filtros (5 min, 15 min, 1 h, 6 h, 24 h, 7 dias, ou um número de minutos digitado) trocam a janela, que é sempre relativa a agora. O servidor lê o `readings.csv` de trás para frente, então só o trecho da janela é carregado.

Layout: no topo, os totais gerais (potência agora, energia no período, potência média, pico e tomadas online). Abaixo, o gráfico geral com a potência empilhada por tomada e, por fim, a lista com os dados e o gráfico de cada tomada. Passe o mouse sobre os gráficos para ver os valores.

O servidor só entrega a página e a API: `config.json`, `snapshot.json` e `readings.csv` não ficam acessíveis pelo navegador.

## Observações

- A energia (kWh) é calculada pela integração da potência entre leituras. Intervalos de mais de 10 min (computador desligado) não entram na conta.
- Tudo fica local. Nada é enviado para fora, a não ser as chamadas à API Tuya que você faz no passo 2.

## 6. Dashboard online (VPS)

O dashboard (`server.py` + `index.html`) roda num contêiner Docker atrás do Caddy, em `energy.dudxs.dev`, **sem login**.
O coletor continua no Mac (só ele alcança as tomadas pela rede local) e envia cada leitura para o servidor.

- Servidor: `INGEST_TOKEN` fica em `/opt/energia/.env` na VPS. Sem ele, o `POST /api/ingest` fica desligado.
- Coletor: defina `INGEST_URL` e `INGEST_TOKEN` (veja `deploy/coletor.plist.exemplo` para iniciar com o Mac).
  O que não for enviado fica em `pending.json` e segue na próxima rodada.
- Histórico antigo, uma vez e com o servidor ainda vazio: `python3 collect.py --push-history`.
- `config.json`, `snapshot.json` e `readings.csv` nunca entram no git nem na imagem (`.gitignore` e `.dockerignore`).
