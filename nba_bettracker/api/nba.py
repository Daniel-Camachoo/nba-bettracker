from http.server import BaseHTTPRequestHandler
import json
from datetime import datetime, timezone, timedelta
import requests

HEADERS_NBA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nba.com/",
    "Connection": "keep-alive"
}
URL_SCOREBOARD = "https://cdn.nba.com/static/json/liveData/scoreboard/todaysScoreboard_00.json"
URL_BOXSCORE = "https://cdn.nba.com/static/json/liveData/boxscore/boxscore_{game_id}.json"


def mapear_quarto(period, game_status):
    if game_status == 3:
        return "FIM"
    if game_status == 1 or period <= 1:
        return "1º Q"
    if period == 2:
        return "2º Q"
    if period == 3:
        return "3º Q"
    return "4º Q"


def coletar_dados_nba():
    resp = requests.get(URL_SCOREBOARD, headers=HEADERS_NBA, timeout=8)
    resp.raise_for_status()
    scoreboard = resp.json().get("scoreboard", {})
    games = scoreboard.get("games", [])

    jogos_saida = []
    jogadores_saida = {}

    for g in games:
        game_id = g.get("gameId")
        status = g.get("gameStatus", 1)  # 1 = não iniciado, 2 = ao vivo, 3 = encerrado
        period = g.get("period", 0)
        home = g.get("homeTeam", {})
        away = g.get("awayTeam", {})

        time_casa = home.get("teamTricode", "")
        time_fora = away.get("teamTricode", "")
        placar_casa = int(home.get("score") or 0)
        placar_fora = int(away.get("score") or 0)
        quarto = mapear_quarto(period, status)

        jogos_saida.append({
            "gameId": game_id,
            "timeCasa": time_casa,
            "placarCasa": placar_casa,
            "timeFora": time_fora,
            "placarFora": placar_fora,
            "quarto": quarto,
            "status": status
        })

        # Busca boxscore apenas para jogos ao vivo (2) ou encerrados (3)
        if status in (2, 3) and game_id:
            try:
                bs_resp = requests.get(URL_BOXSCORE.format(game_id=game_id), headers=HEADERS_NBA, timeout=8)
                if bs_resp.status_code != 200:
                    continue
                game_bs = bs_resp.json().get("game", {})

                for side_key in ("homeTeam", "awayTeam"):
                    team_bs = game_bs.get(side_key, {})
                    tricode = team_bs.get("teamTricode", "")
                    for p in team_bs.get("players", []):
                        nome = p.get("name") or f"{p.get('firstName', '')} {p.get('familyName', '')}".strip()
                        if not nome:
                            continue
                        stats = p.get("statistics", {})
                        pts = int(stats.get("points") or 0)
                        reb = int(stats.get("reboundsTotal") or 0)
                        ast = int(stats.get("assists") or 0)
                        tres = int(stats.get("threePointersMade") or 0)
                        em_quadra = (status == 2) and (p.get("oncourt") == "1")

                        jogadores_saida[nome] = {
                            "jogador": nome,
                            "time": tricode,
                            "timeCasa": time_casa,
                            "placarCasa": placar_casa,
                            "timeFora": time_fora,
                            "placarFora": placar_fora,
                            "quarto": quarto,
                            "emQuadra": em_quadra,
                            "encerrado": status == 3,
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

    fuso_br = timezone(timedelta(hours=-3))
    agora_br = datetime.now(fuso_br).strftime("%d/%m/%Y %H:%M:%S")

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
            # Cache de 45s na CDN da Vercel para atualizar a cada 1 min sem sobrecarregar a NBA
            self.send_header("Cache-Control", "s-maxage=45, stale-while-revalidate=15")
            self.end_headers()
            self.wfile.write(body)
        except Exception as e:
            erro = json.dumps({"erro": str(e)}, ensure_ascii=False).encode("utf-8")
            self.send_response(500)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(erro)
