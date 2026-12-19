from http.server import BaseHTTPRequestHandler
import json
from datetime import datetime, timezone, timedelta
import requests

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/json"
}

URL_SCOREBOARD = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard"
URL_SUMMARY = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/summary?event={event_id}"
FUSO_BR = timezone(timedelta(hours=-3))


def mapear_quarto(period, state):
    if state == "post":
        return "FIM"
    if state == "pre" or period <= 1:
        return "1º Q"
    if period == 2:
        return "2º Q"
    if period == 3:
        return "3º Q"
    return "4º Q"


def formatar_horario_br(iso_str):
    if not iso_str:
        return ""
    try:
        dt_utc = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        return dt_utc.astimezone(FUSO_BR).strftime("%H:%M")
    except Exception:
        return ""


def coletar_dados_nba():
    resp = requests.get(URL_SCOREBOARD, headers=HEADERS, timeout=10)
    resp.raise_for_status()
    events = resp.json().get("events", [])

    jogos_saida = []
    jogadores_saida = {}

    for ev in events:
        event_id = ev.get("id")
        status_obj = ev.get("status", {})
        state = status_obj.get("type", {}).get("state", "pre")  # pre, in, post
        period = int(status_obj.get("period") or 0)
        relogio = status_obj.get("displayClock") or ""  # ex: "07:42" (regressivo NBA)
        quarto = mapear_quarto(period, state)
        horario_br = formatar_horario_br(ev.get("date"))

        competitions = ev.get("competitions", [])
        if not competitions:
            continue
        competitors = competitions[0].get("competitors", [])

        home = next((c for c in competitors if c.get("homeAway") == "home"), {})
        away = next((c for c in competitors if c.get("homeAway") == "away"), {})

        time_casa = home.get("team", {}).get("abbreviation", "")
        time_fora = away.get("team", {}).get("abbreviation", "")
        placar_casa = int(home.get("score") or 0)
        placar_fora = int(away.get("score") or 0)

        status_num = 3 if state == "post" else (2 if state == "in" else 1)

        jogos_saida.append({
            "gameId": event_id,
            "timeCasa": time_casa,
            "placarCasa": placar_casa,
            "timeFora": time_fora,
            "placarFora": placar_fora,
            "quarto": quarto,
            "relogio": relogio if state == "in" else "",
            "horario": horario_br,
            "status": status_num
        })

        # Busca boxscore apenas para jogos ao vivo ("in") ou encerrados ("post")
        if state in ("in", "post") and event_id:
            try:
                bs_resp = requests.get(URL_SUMMARY.format(event_id=event_id), headers=HEADERS, timeout=10)
                if bs_resp.status_code != 200:
                    continue
                boxscore = bs_resp.json().get("boxscore", {})

                for team_block in boxscore.get("players", []):
                    tricode = team_block.get("team", {}).get("abbreviation", "")
                    statistics_list = team_block.get("statistics", [])
                    if not statistics_list:
                        continue

                    stats_obj = statistics_list[0]
                    labels = stats_obj.get("labels", [])  # ex: ['MIN', 'PTS', 'FG', '3PT', 'FT', 'REB', 'AST', ...]
                    idx_min = labels.index("MIN") if "MIN" in labels else -1
                    idx_pts = labels.index("PTS") if "PTS" in labels else -1
                    idx_reb = labels.index("REB") if "REB" in labels else -1
                    idx_ast = labels.index("AST") if "AST" in labels else -1
                    idx_3pt = labels.index("3PT") if "3PT" in labels else -1

                    for ath in stats_obj.get("athletes", []):
                        nome = ath.get("athlete", {}).get("displayName", "").strip()
                        if not nome:
                            continue
                        vals = ath.get("stats", [])
                        if not vals or ath.get("didNotPlay"):
                            continue

                        def pegar_int(idx):
                            if idx < 0 or idx >= len(vals):
                                return 0
                            try:
                                return int(str(vals[idx]).split("-")[0])
                            except ValueError:
                                return 0

                        minutos = str(vals[idx_min]).strip() if (0 <= idx_min < len(vals)) else ""
                        pts = pegar_int(idx_pts)
                        reb = pegar_int(idx_reb)
                        ast = pegar_int(idx_ast)
                        tres = pegar_int(idx_3pt)
                        em_quadra = (state == "in") and bool(ath.get("starter"))

                        jogadores_saida[nome] = {
                            "jogador": nome,
                            "time": tricode,
                            "timeCasa": time_casa,
                            "placarCasa": placar_casa,
                            "timeFora": time_fora,
                            "placarFora": placar_fora,
                            "quarto": quarto,
                            "relogio": relogio if state == "in" else "",
                            "minutos": minutos,
                            "emQuadra": em_quadra,
                            "encerrado": state == "post",
                            "stats": {
                                "Pontos": pts,
                                "Rebotes": reb,
                                "Assistências": ast,
                                "Cestas de 3": tres,
                                "PR (Pts+Reb)": pts + reb,
                                "PA (Pts+Ast)": pts + ast,
                                "RA (Reb+Ast)": reb + ast,
                                "PRA (Pts+Reb+Ast)": pts + reb + ast
                            }
                        }
            except Exception:
                continue

    agora_br = datetime.now(FUSO_BR).strftime("%d/%m/%Y %H:%M:%S")

    return {
        "atualizadoEm": agora_br,
        "totalJogos": len(jogos_saida),
        "jogos": jogos_saida,
        "jogadores": jogadores_saida
    }


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        try:
            payload = coletar_dados_nba()
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")

            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "s-maxage=45, stale-while-revalidate=15")
            self.end_headers()
            self.wfile.write(body)
        except Exception as e:
            erro = json.dumps({"erro": str(e)}, ensure_ascii=False).encode("utf-8")
            self.send_response(500)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(erro)
