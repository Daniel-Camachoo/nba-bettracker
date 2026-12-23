from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from http.server import BaseHTTPRequestHandler
import json
import time
import requests

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/json",
}

URL_SCOREBOARD = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard"
URL_SUMMARY = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/summary?event={event_id}"
URL_ROSTER = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/teams/{team_id}/roster"

# Cache simples em memoria (vale enquanto a instancia da funcao estiver "quente").
# Elencos mudam pouco, entao 6 horas e suficiente.
_CACHE_ELENCO = {}
_TTL_ELENCO = 6 * 60 * 60


def buscar_elenco(team_id, tricode):
    """Devolve [{'jogador': nome, 'time': sigla}] do elenco de um time. Nunca levanta erro."""
    agora = time.time()
    em_cache = _CACHE_ELENCO.get(team_id)
    if em_cache and agora - em_cache[0] < _TTL_ELENCO:
        return em_cache[1]

    try:
        resp = requests.get(URL_ROSTER.format(team_id=team_id), headers=HEADERS, timeout=5)
        if resp.status_code != 200:
            return []
        atletas = resp.json().get("athletes", []) or []
    except Exception:
        return []

    planos = []
    for item in atletas:
        if isinstance(item, dict) and isinstance(item.get("items"), list):
            planos.extend(item["items"])
        else:
            planos.append(item)

    elenco = []
    for atleta in planos:
        if not isinstance(atleta, dict):
            continue
        nome = (atleta.get("displayName") or atleta.get("fullName") or "").strip()
        if nome:
            elenco.append({"jogador": nome, "time": tricode})

    if elenco:
        _CACHE_ELENCO[team_id] = (agora, elenco)
    return elenco


def coletar_catalogo(times_pre):
    """times_pre: lista de (team_id, tricode) dos jogos que ainda nao comecaram."""
    if not times_pre:
        return []
    try:
        with ThreadPoolExecutor(max_workers=6) as pool:
            listas = list(pool.map(lambda t: buscar_elenco(*t), times_pre))
    except Exception:
        return []
    catalogo = {}
    for lista in listas:
        for item in lista:
            catalogo[item["jogador"]] = item
    return list(catalogo.values())


def _buscar_boxscore_evento(meta):
    """Busca e extrai jogadores do summary de um unico evento. Nunca levanta erro."""
    event_id = meta["event_id"]
    state = meta["state"]
    status_jogo = meta["status_jogo"]
    status_detalhe = meta["status_detalhe"]
    quarto = meta["quarto"]
    relogio_limpo = meta["relogio_limpo"]
    time_casa = meta["time_casa"]
    placar_casa = meta["placar_casa"]
    time_fora = meta["time_fora"]
    placar_fora = meta["placar_fora"]

    jogadores = {}
    try:
        bs_resp = requests.get(URL_SUMMARY.format(event_id=event_id), headers=HEADERS, timeout=5)
        if bs_resp.status_code != 200:
            return jogadores
        boxscore = bs_resp.json().get("boxscore", {})

        for team_block in boxscore.get("players", []):
            tricode = team_block.get("team", {}).get("abbreviation", "")
            statistics_list = team_block.get("statistics", [])
            if not statistics_list:
                continue

            stats_obj = statistics_list[0]
            labels = stats_obj.get("labels", [])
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

                minutos = str(vals[idx_min]).strip() if 0 <= idx_min < len(vals) else ""
                pts = pegar_int(idx_pts)
                reb = pegar_int(idx_reb)
                ast = pegar_int(idx_ast)
                tres = pegar_int(idx_3pt)
                em_quadra = (
                    (state == "in")
                    and status_jogo != "INTERVALO"
                    and bool(ath.get("active"))
                    and minutos not in ("", "0", "0:00", "DNP")
                )

                jogadores[nome] = {
                    "jogador": nome,
                    "time": tricode,
                    "timeCasa": time_casa,
                    "placarCasa": placar_casa,
                    "timeFora": time_fora,
                    "placarFora": placar_fora,
                    "quarto": quarto,
                    "relogio": relogio_limpo,
                    "statusJogo": status_jogo,
                    "statusDetalhe": status_detalhe,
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
                        "PRA (Pts+Reb+Ast)": pts + reb + ast,
                        "pontos": pts,
                        "rebotes": reb,
                        "assistencias": ast,
                    },
                }
    except Exception:
        return {}
    return jogadores


def mapear_status_e_quarto(period, state, status_type):
    desc = (status_type.get("description") or "").lower()
    short_detail = (status_type.get("shortDetail") or "").lower()
    detail = (status_type.get("detail") or "").lower()
    texto = f"{desc} {short_detail} {detail}"

    if state == "post":
        return "FIM", "ENCERRADO", status_type.get("shortDetail") or "Encerrado"

    if state == "pre":
        return "PRE", "PRE", status_type.get("shortDetail") or ""

    if "halftime" in texto or "half" in texto or status_type.get("name") == "STATUS_HALFTIME":
        return "2º Q", "INTERVALO", "Intervalo"

    status_jogo = "AO_VIVO"
    if "timeout" in texto or "time-out" in texto:
        status_jogo = "TIMEOUT"

    if period <= 1:
        quarto = "1º Q"
    elif period == 2:
        quarto = "2º Q"
    elif period == 3:
        quarto = "3º Q"
    elif period == 4:
        quarto = "4º Q"
    else:
        quarto = f"OT{period - 4}"
        if status_jogo == "AO_VIVO":
            status_jogo = "PRORROGACAO"

    return quarto, status_jogo, status_type.get("shortDetail") or ""


def coletar_dados_nba():
    resp = requests.get(URL_SCOREBOARD, headers=HEADERS, timeout=5)
    resp.raise_for_status()
    events = resp.json().get("events", [])

    fuso_br = timezone(timedelta(hours=-3))
    jogos_saida = []
    jogadores_saida = {}
    times_pre = []
    eventos_para_boxscore = []

    for ev in events:
        event_id = ev.get("id")
        status_obj = ev.get("status", {})
        status_type = status_obj.get("type", {})
        state = status_type.get("state", "pre")
        period = int(status_obj.get("period") or 0)
        clock = (status_obj.get("displayClock") or "").strip()

        quarto, status_jogo, status_detalhe = mapear_status_e_quarto(period, state, status_type)

        competitions = ev.get("competitions", [])
        if not competitions:
            continue
        competitors = competitions[0].get("competitors", [])

        home = next((c for c in competitors if c.get("homeAway") == "home"), {})
        away = next((c for c in competitors if c.get("homeAway") == "away"), {})

        time_casa = home.get("team", {}).get("abbreviation", "")
        time_fora = away.get("team", {}).get("abbreviation", "")

        if state == "pre":
            for comp in (home, away):
                id_time = comp.get("team", {}).get("id")
                sigla = comp.get("team", {}).get("abbreviation", "")
                if id_time and (id_time, sigla) not in times_pre:
                    times_pre.append((id_time, sigla))

        placar_casa = int(home.get("score") or 0)
        placar_fora = int(away.get("score") or 0)

        horario_br = ""
        data_iso = ev.get("date")
        if data_iso and state == "pre":
            try:
                dt_utc = datetime.fromisoformat(data_iso.replace("Z", "+00:00"))
                horario_br = dt_utc.astimezone(fuso_br).strftime("%H:%M")
            except Exception:
                horario_br = ""

        status_num = 3 if state == "post" else (2 if state == "in" else 1)
        relogio_limpo = "" if state != "in" or status_jogo == "INTERVALO" else clock

        jogos_saida.append({
            "gameId": event_id,
            "timeCasa": time_casa,
            "placarCasa": placar_casa,
            "timeFora": time_fora,
            "placarFora": placar_fora,
            "quarto": quarto,
            "relogio": relogio_limpo,
            "statusJogo": status_jogo,
            "statusDetalhe": status_detalhe,
            "horario": horario_br,
            "status": status_num,
        })

        if state in ("in", "post") and event_id:
            eventos_para_boxscore.append({
                "event_id": event_id,
                "state": state,
                "status_jogo": status_jogo,
                "status_detalhe": status_detalhe,
                "quarto": quarto,
                "relogio_limpo": relogio_limpo,
                "time_casa": time_casa,
                "placar_casa": placar_casa,
                "time_fora": time_fora,
                "placar_fora": placar_fora,
            })

    # Busca boxscores e elencos em paralelo
    with ThreadPoolExecutor(max_workers=8) as pool:
        futuro_catalogo = pool.submit(coletar_catalogo, times_pre)
        resultados_bs = list(pool.map(_buscar_boxscore_evento, eventos_para_boxscore)) if eventos_para_boxscore else []
        for mapa in resultados_bs:
            jogadores_saida.update(mapa)
        catalogo = futuro_catalogo.result()

    agora_br = datetime.now(fuso_br).strftime("%d/%m/%Y %H:%M:%S")

    return {
        "atualizadoEm": agora_br,
        "totalJogos": len(jogos_saida),
        "jogos": jogos_saida,
        "jogadores": jogadores_saida,
        "catalogo": catalogo,
    }


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        try:
            payload = coletar_dados_nba()
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")

            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        except Exception as e:
            erro = json.dumps({"erro": str(e)}, ensure_ascii=False).encode("utf-8")
            self.send_response(500)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(erro)
