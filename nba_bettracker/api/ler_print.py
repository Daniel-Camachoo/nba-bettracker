import json
import math
import os
import re
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler

PRIMARY_MODEL = os.environ.get("GEMINI_VISION_MODEL", "gemini-3.5-flash-lite").strip()

MODEL_CANDIDATES = []
for _modelo in (
    PRIMARY_MODEL,
    "gemini-3.5-flash-lite",
    "gemini-2.5-flash-lite",
    "gemini-2.5-flash",
):
    if _modelo and _modelo not in MODEL_CANDIDATES:
        MODEL_CANDIDATES.append(_modelo)

RETRYABLE_STATUS = {429, 500, 502, 503, 504}
MAX_RETRIES_PER_MODEL = 2

SIGLAS_TIMES = {
    "ATLANTA HAWKS": "ATL",
    "BOSTON CELTICS": "BOS",
    "BROOKLYN NETS": "BKN",
    "CHARLOTTE HORNETS": "CHA",
    "CHICAGO BULLS": "CHI",
    "CLEVELAND CAVALIERS": "CLE",
    "DALLAS MAVERICKS": "DAL",
    "DENVER NUGGETS": "DEN",
    "DETROIT PISTONS": "DET",
    "GOLDEN STATE WARRIORS": "GSW",
    "HOUSTON ROCKETS": "HOU",
    "INDIANA PACERS": "IND",
    "LA CLIPPERS": "LAC",
    "LOS ANGELES CLIPPERS": "LAC",
    "LOS ANGELES LAKERS": "LAL",
    "MEMPHIS GRIZZLIES": "MEM",
    "MIAMI HEAT": "MIA",
    "MILWAUKEE BUCKS": "MIL",
    "MINNESOTA TIMBERWOLVES": "MIN",
    "NEW ORLEANS PELICANS": "NOP",
    "NEW YORK KNICKS": "NYK",
    "OKLAHOMA CITY THUNDER": "OKC",
    "ORLANDO MAGIC": "ORL",
    "PHILADELPHIA 76ERS": "PHI",
    "PHOENIX SUNS": "PHX",
    "PORTLAND TRAIL BLAZERS": "POR",
    "SACRAMENTO KINGS": "SAC",
    "SAN ANTONIO SPURS": "SAS",
    "TORONTO RAPTORS": "TOR",
    "UTAH JAZZ": "UTA",
    "WASHINGTON WIZARDS": "WAS",
}

MERCADOS_VALIDOS = {
    "pontos": "Pontos",
    "rebotes": "Rebotes",
    "assistencias": "Assistências",
    "assistências": "Assistências",
    "cestas de 3": "Cestas de 3",
    "3pt": "Cestas de 3",
    "pr (pts+reb)": "PR (Pts+Reb)",
    "pr": "PR (Pts+Reb)",
    "pts+reb": "PR (Pts+Reb)",
    "pa (pts+ast)": "PA (Pts+Ast)",
    "pa": "PA (Pts+Ast)",
    "pts+ast": "PA (Pts+Ast)",
    "ra (reb+ast)": "RA (Reb+Ast)",
    "ra": "RA (Reb+Ast)",
    "reb+ast": "RA (Reb+Ast)",
    "pra (pts+reb+ast)": "PRA (Pts+Reb+Ast)",
    "pra": "PRA (Pts+Reb+Ast)",
    "pts+reb+ast": "PRA (Pts+Reb+Ast)",
    "duplo-duplo": "Duplo-Duplo",
    "duplo duplo": "Duplo-Duplo",
    "vitória do time": "Vitória do Time",
    "vitoria do time": "Vitória do Time",
    "total pontos time": "Total Pontos Time",
    "total de pontos do time": "Total Pontos Time",
    "total pontos jogo": "Total Pontos Jogo",
    "total de pontos no jogo": "Total Pontos Jogo",
}

SYSTEM_PROMPT = """Você extrai dados de bilhetes de apostas de basquete/NBA a partir de um print.
Responda APENAS com um JSON válido, sem markdown e sem texto extra, neste formato:
{
  "casa": "string",
  "valor": "string (ex: 50.00)",
  "odd": "string (ex: 1.50)",
  "selecoes": [
    {
      "jogador": "string (nome do atleta ou sigla do time em mercados de time, ex: BOS)",
      "jogo": "string (APENAS siglas de 3 letras, ex: CHA x OKC, BOS x DET)",
      "mercado": "Pontos | Rebotes | Assistências | Cestas de 3 | PR (Pts+Reb) | PA (Pts+Ast) | RA (Reb+Ast) | PRA (Pts+Reb+Ast) | Duplo-Duplo | Vitória do Time | Total Pontos Time | Total Pontos Jogo",
      "meta": "string (ex: 25, 2, 1)"
    }
  ]
}
Regras:
- Ignore linhas de confronto (ex: Boston Celtics x Detroit Pistons) e nomes soltos de times quando forem apenas o cabeçalho do jogo.
- No campo "jogo", use SEMPRE abreviações de 3 letras separadas por ' x ' (ex: CHA x OKC).
- Para odd alterada (ex: 1,10 > 1,50), use a odd final (1.50).
- Para linhas tipo 'mais 9,5' ou 'over 9.5', arredonde para o próximo número inteiro (10).
- Para Vitória do Time, use meta '1'. Para Duplo-Duplo, use meta '2'.
- Não invente dados ausentes; use string vazia '' quando não houver certeza.
"""


def _extrair_json(texto: str) -> dict:
    limpo = (texto or "").strip()
    limpo = re.sub(r"^```(?:json)?\s*", "", limpo, flags=re.IGNORECASE)
    limpo = re.sub(r"\s*```$", "", limpo)
    try:
        return json.loads(limpo)
    except json.JSONDecodeError:
        match = re.search(r"\{[\s\S]*\}", limpo)
        if not match:
            raise ValueError("Resposta do modelo não contém JSON válido.")
        return json.loads(match.group(0))


def _normalizar_mercado(mercado_raw: str) -> str:
    chave = re.sub(r"\s+", " ", str(mercado_raw or "").strip().lower())
    return MERCADOS_VALIDOS.get(chave, str(mercado_raw or "Pontos").strip() or "Pontos")


def _normalizar_jogo(jogo_raw: str) -> str:
    texto = re.sub(r"\s+", " ", str(jogo_raw or "").strip().upper())
    if not texto:
        return ""
    partes = re.split(r"\s*(?:X|VS|@|-|–|—)\s*", texto)
    if len(partes) == 2:
        esq_raw = partes[0].strip()
        dir_raw = partes[1].strip()
        esq = SIGLAS_TIMES.get(esq_raw, esq_raw if len(esq_raw) == 3 and esq_raw.isalpha() else esq_raw[:3])
        dir_ = SIGLAS_TIMES.get(dir_raw, dir_raw if len(dir_raw) == 3 and dir_raw.isalpha() else dir_raw[:3])
        return f"{esq} x {dir_}"
    return SIGLAS_TIMES.get(texto, texto[:3] if len(texto) > 3 else texto)


def _normalizar_numero_str(valor_raw) -> str:
    if valor_raw is None:
        return ""
    texto = str(valor_raw).strip()
    if not texto:
        return ""
    texto = re.sub(r"[^\d,.]", "", texto)
    if "," in texto and "." in texto:
        texto = texto.replace(".", "").replace(",", ".")
    else:
        texto = texto.replace(",", ".")
    return texto


def _normalizar_meta(meta_raw) -> str:
    if isinstance(meta_raw, (list, dict)):
        return ""
    num_str = _normalizar_numero_str(meta_raw)
    if not num_str:
        return ""
    try:
        return str(math.ceil(float(num_str)))
    except (ValueError, TypeError):
        return num_str


def _normalizar_payload(raw: dict, modelo_usado: str) -> dict:
    selecoes_out = []
    for item in raw.get("selecoes") or []:
        if not isinstance(item, dict):
            continue
        jogador = str(item.get("jogador") or "").strip()
        jogo = _normalizar_jogo(item.get("jogo"))
        mercado = _normalizar_mercado(item.get("mercado"))
        meta = _normalizar_meta(item.get("meta"))

        if mercado == "Vitória do Time" and not meta:
            meta = "1"
        elif mercado == "Duplo-Duplo" and not meta:
            meta = "2"

        if jogador or mercado:
            selecoes_out.append({
                "jogador": jogador,
                "jogo": jogo,
                "mercado": mercado,
                "meta": meta,
            })

    return {
        "ok": True,
        "provider": "gemini",
        "model": modelo_usado,
        "casa": str(raw.get("casa") or "").strip(),
        "valor": _normalizar_numero_str(raw.get("valor")),
        "odd": _normalizar_numero_str(raw.get("odd")),
        "selecoes": selecoes_out,
    }


def _extrair_imagem_e_mime(mime_type: str, image_base64: str) -> tuple[str, str]:
    mime_limpo = (mime_type or "image/png").strip().lower()
    dados = (image_base64 or "").strip()

    if dados.startswith("data:"):
        cabecalho, _, corpo = dados.partition(",")
        match_mime = re.match(r"^data:([a-z0-9.+-]+/[a-z0-9.+-]+);base64", cabecalho, flags=re.IGNORECASE)
        if match_mime:
            mime_limpo = match_mime.group(1).lower()
        dados = corpo.strip()

    if mime_limpo not in {"image/png", "image/jpeg", "image/jpg", "image/webp"}:
        mime_limpo = "image/png"
    elif mime_limpo == "image/jpg":
        mime_limpo = "image/jpeg"

    return mime_limpo, dados


def _chamar_gemini_com_retry(api_key: str, modelo: str, payload_bytes: bytes):
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{modelo}:generateContent?key={api_key}"
    )

    ultimo_erro = None
    for tentativa in range(MAX_RETRIES_PER_MODEL + 1):
        req = urllib.request.Request(
            url,
            data=payload_bytes,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=22) as resp:
                return json.loads(resp.read().decode("utf-8")), None
        except urllib.error.HTTPError as e:
            status = e.code
            raw_err = ""
            try:
                raw_err = e.read().decode("utf-8", errors="replace")[:500]
            except Exception:
                raw_err = ""
            ultimo_erro = {
                "status": status,
                "model": modelo,
                "detail": raw_err,
                "retryable": status in RETRYABLE_STATUS,
            }
            if status in RETRYABLE_STATUS and tentativa < MAX_RETRIES_PER_MODEL:
                time.sleep(0.8 * (tentativa + 1))
                continue
            return None, ultimo_erro
        except Exception as e:
            ultimo_erro = {
                "status": 502,
                "model": modelo,
                "detail": str(e),
                "retryable": True,
            }
            if tentativa < MAX_RETRIES_PER_MODEL:
                time.sleep(0.8 * (tentativa + 1))
                continue
            return None, ultimo_erro

    return None, ultimo_erro


class handler(BaseHTTPRequestHandler):
    def _send_json(self, status: int, data: dict):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self._send_json(204, {"ok": True})

    def do_POST(self):
        api_key = os.environ.get("GEMINI_API_KEY", "").strip()
        if not api_key:
            self._send_json(503, {
                "ok": False,
                "provider": "gemini",
                "fallback_local": True,
                "error": "GEMINI_API_KEY não configurada.",
            })
            return

        try:
            content_length = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            content_length = 0

        if content_length <= 0 or content_length > 8 * 1024 * 1024:
            self._send_json(400, {
                "ok": False,
                "provider": "gemini",
                "fallback_local": True,
                "error": "Payload inválido ou grande demais.",
            })
            return

        try:
            body = json.loads(self.rfile.read(content_length).decode("utf-8"))
        except Exception:
            self._send_json(400, {
                "ok": False,
                "provider": "gemini",
                "fallback_local": True,
                "error": "JSON inválido no corpo da requisição.",
            })
            return

        mime_type, image_base64 = _extrair_imagem_e_mime(
            body.get("mimeType"),
            body.get("imageBase64"),
        )
        if not image_base64:
            self._send_json(400, {
                "ok": False,
                "provider": "gemini",
                "fallback_local": True,
                "error": "imageBase64 é obrigatório.",
            })
            return

        payload = {
            "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [
                {
                    "parts": [
                        {"text": "Extraia os dados deste bilhete de apostas no JSON especificado."},
                        {"inline_data": {"mime_type": mime_type, "data": image_base64}},
                    ]
                }
            ],
            "generationConfig": {
                "temperature": 0.1,
                "responseMimeType": "application/json",
            },
        }
        payload_bytes = json.dumps(payload).encode("utf-8")

        tentativas_falhas = []
        for modelo in MODEL_CANDIDATES:
            data, erro = _chamar_gemini_com_retry(api_key, modelo, payload_bytes)
            if erro is not None:
                tentativas_falhas.append(erro)
                if erro.get("status") in {400, 401, 403}:
                    break
                continue

            texto_resposta = ""
            try:
                candidates = data.get("candidates") or []
                parts = ((candidates[0].get("content") or {}).get("parts") or []) if candidates else []
                texto_resposta = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
                parsed = _extrair_json(texto_resposta)
                self._send_json(200, _normalizar_payload(parsed, modelo))
                return
            except Exception as e:
                tentativas_falhas.append({
                    "status": 500,
                    "model": modelo,
                    "detail": f"Parse error: {e} | raw: {(texto_resposta or '')[:300]}",
                    "retryable": True,
                })
                continue

        ultimo = tentativas_falhas[-1] if tentativas_falhas else {"status": 502, "model": PRIMARY_MODEL, "detail": ""}
        status_final = int(ultimo.get("status") or 502)
        msg = (
            "Limite de requisições da Gemini API atingido."
            if status_final == 429
            else "Falha na API do Gemini."
        )
        self._send_json(status_final, {
            "ok": False,
            "provider": "gemini",
            "fallback_local": True,
            "error": msg,
            "upstream_status": status_final,
            "upstream_model": ultimo.get("model", PRIMARY_MODEL),
            "upstream_detail": ultimo.get("detail", ""),
            "attempts": tentativas_falhas,
        })
