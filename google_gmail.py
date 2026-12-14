import base64
from datetime import datetime, timezone
from email.utils import parseaddr
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import secrets
import time
from urllib.parse import parse_qs, urlencode, urlsplit
import webbrowser

import requests

from outlook_graph import (
    ASSUNTO_SISP,
    ASSUNTO_TESTE,
    REMETENTE_SISP,
    TOLERANCIA_RELOGIO,
    extrair_codigo_sisp,
)

URL_AUTH_GOOGLE = "https://accounts.google.com/o/oauth2/v2/auth"
URL_TOKEN_GOOGLE = "https://oauth2.googleapis.com/token"
URL_GMAIL_MENSAGENS = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
ESCOPO_GMAIL_LEITURA = "https://www.googleapis.com/auth/gmail.readonly"


def _validar_credenciais_google(client_id: str, client_secret: str) -> tuple[str, str]:
    client_id = client_id.strip()
    client_secret = client_secret.strip()
    if not client_id or ".apps.googleusercontent.com" not in client_id:
        raise ValueError(
            "Informe um ID do cliente (Client ID) válido do Google (terminado em .apps.googleusercontent.com)."
        )
    if not client_secret:
        raise ValueError("Informe a chave secreta do cliente (Client Secret) do Google.")
    return client_id, client_secret


def _gerar_pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _capturar_codigo_oauth(url_autorizacao: str, estado_esperado: str, servidor: HTTPServer, timeout: int = 120) -> str:
    resultado: dict[str, str | None] = {"code": None, "error": None, "state": None}

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            params = parse_qs(urlsplit(self.path).query)
            resultado["code"] = (params.get("code") or [None])[0]
            resultado["error"] = (params.get("error") or [None])[0]
            resultado["state"] = (params.get("state") or [None])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            if resultado["error"] or not resultado["code"]:
                mensagem = "Autorização não concluída. Você pode fechar esta aba e voltar ao Despachador."
            else:
                mensagem = "Autorização concluída. Você pode fechar esta aba e voltar ao Despachador."
            self.wfile.write(f"<html><body><p>{mensagem}</p></body></html>".encode("utf-8"))

        def log_message(self, format, *args):
            return

    servidor.RequestHandlerClass = _Handler
    servidor.timeout = 1.0
    if not webbrowser.open(url_autorizacao):
        raise RuntimeError("Não foi possível abrir o navegador para autorizar a conta Google.")

    prazo = time.monotonic() + timeout
    while resultado["code"] is None and resultado["error"] is None:
        if time.monotonic() >= prazo:
            raise RuntimeError("O login da conta Google não foi concluído dentro do tempo limite.")
        servidor.handle_request()

    if resultado["error"]:
        raise RuntimeError("A autorização do Google foi cancelada ou recusada.")
    if resultado["state"] != estado_esperado or not resultado["code"]:
        raise RuntimeError("A resposta da autorização do Google é inválida. Tente novamente.")
    return resultado["code"]


def _adquirir_token_google(client_id: str, client_secret: str, *, prompt: str | None = None, timeout: int = 120) -> str:
    client_id, client_secret = _validar_credenciais_google(client_id, client_secret)
    verifier, challenge = _gerar_pkce()
    estado = secrets.token_urlsafe(24)

    try:
        servidor = HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    except OSError:
        raise RuntimeError("Não foi possível abrir o endereço local de retorno para autenticar no Google.") from None

    try:
        porta = servidor.server_address[1]
        redirect_uri = f"http://127.0.0.1:{porta}"
        parametros = {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": ESCOPO_GMAIL_LEITURA,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": estado,
            "access_type": "online",
        }
        if prompt:
            parametros["prompt"] = prompt
        url_autorizacao = f"{URL_AUTH_GOOGLE}?{urlencode(parametros)}"
        codigo = _capturar_codigo_oauth(url_autorizacao, estado, servidor, timeout=timeout)
    finally:
        servidor.server_close()

    try:
        resposta = requests.post(
            URL_TOKEN_GOOGLE,
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "code": codigo,
                "code_verifier": verifier,
                "grant_type": "authorization_code",
                "redirect_uri": redirect_uri,
            },
            timeout=15,
            allow_redirects=False,
        )
    except requests.RequestException:
        raise RuntimeError("Falha de conexão com o Google ao concluir a autorização. Tente novamente.") from None

    if resposta.status_code != 200:
        raise RuntimeError(
            "A autorização do Google não foi concluída. Confira o Client ID, o Client Secret e se a Gmail API está ativada."
        )

    try:
        token = resposta.json().get("access_token")
    except (AttributeError, ValueError):
        token = None
    if not token:
        raise RuntimeError("O Google não retornou o token de acesso esperado.")
    return token


def _cabecalho(payload: dict, nome: str) -> str:
    alvo = nome.casefold()
    for item in payload.get("headers") or []:
        if isinstance(item, dict) and str(item.get("name", "")).casefold() == alvo:
            return str(item.get("value") or "")
    return ""


def _decodificar_base64url(dados: str) -> str:
    if not dados:
        return ""
    preenchido = dados + "=" * (-len(dados) % 4)
    try:
        return base64.urlsafe_b64decode(preenchido.encode("ascii")).decode("utf-8", errors="replace")
    except (ValueError, UnicodeEncodeError):
        return ""


def _extrair_textos_payload(payload: dict) -> list[str]:
    if not isinstance(payload, dict):
        return []
    textos: list[str] = []
    corpo = payload.get("body")
    if isinstance(corpo, dict) and corpo.get("data"):
        mime = str(payload.get("mimeType") or "").casefold()
        if not mime or mime.startswith("text/"):
            textos.append(_decodificar_base64url(str(corpo["data"])))
    for parte in payload.get("parts") or []:
        textos.extend(_extrair_textos_payload(parte))
    return textos


def _data_interna_utc(mensagem: dict) -> datetime:
    ms = int(mensagem["internalDate"])
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc)


def _requisitar_gmail(url: str, token: str, params: dict | None = None) -> dict:
    try:
        resposta = requests.get(
            url,
            headers={"Authorization": f"Bearer {token}"},
            params=params,
            timeout=15,
            allow_redirects=False,
        )
    except requests.RequestException:
        raise RuntimeError("Falha de conexão com a Gmail API. Tente novamente.") from None

    if resposta.status_code in (401, 403):
        raise RuntimeError(
            "A Gmail API recusou o acesso. Confira se a Gmail API está ativada e se o escopo gmail.readonly foi autorizado."
        )
    if resposta.status_code != 200:
        raise RuntimeError(f"A Gmail API retornou HTTP {resposta.status_code}. Tente novamente.")

    try:
        dados = resposta.json()
        if not isinstance(dados, dict):
            raise TypeError
        return dados
    except (AttributeError, TypeError, ValueError):
        raise RuntimeError("A Gmail API retornou dados inesperados.") from None


def obter_token_gmail(client_id: str, client_secret: str) -> str:
    """Obtém token em memória com permissão delegada somente leitura no Gmail para esta tentativa."""
    return _adquirir_token_google(client_id, client_secret, prompt=None)


def buscar_codigo_sisp_gmail(
    token: str,
    a_partir_de: datetime,
    *,
    timeout: int = 90,
    intervalo: float = 3.0,
) -> str | None:
    """Consulta periodicamente o código de uso único do SISP recebido no Gmail após a solicitação."""
    if a_partir_de.tzinfo is None:
        raise ValueError("a_partir_de deve conter fuso horário.")
    limite_data = a_partir_de.astimezone(timezone.utc) - TOLERANCIA_RELOGIO
    prazo = time.monotonic() + timeout
    consulta = f'from:{REMETENTE_SISP} subject:"{ASSUNTO_SISP}"'

    while True:
        listagem = _requisitar_gmail(URL_GMAIL_MENSAGENS, token, {"q": consulta, "maxResults": 5})
        mensagens = listagem.get("messages") or []
        if not isinstance(mensagens, list):
            raise RuntimeError("A Gmail API retornou dados inesperados ao buscar o código do SISP.")

        for item in mensagens:
            msg_id = item.get("id") if isinstance(item, dict) else None
            if not msg_id:
                continue
            detalhe = _requisitar_gmail(f"{URL_GMAIL_MENSAGENS}/{msg_id}", token, {"format": "full"})
            try:
                recebida = _data_interna_utc(detalhe)
            except (KeyError, TypeError, ValueError):
                continue
            if recebida < limite_data:
                continue
            payload = detalhe.get("payload") or {}
            _, endereco = parseaddr(_cabecalho(payload, "From"))
            assunto = _cabecalho(payload, "Subject").strip()
            if endereco.strip().casefold() != REMETENTE_SISP or assunto != ASSUNTO_SISP:
                continue
            for texto in (*_extrair_textos_payload(payload), str(detalhe.get("snippet") or "")):
                codigo = extrair_codigo_sisp(texto)
                if codigo:
                    return codigo

        restante = prazo - time.monotonic()
        if restante <= 0:
            return None
        time.sleep(min(intervalo, restante))


def testar_google(client_id: str, client_secret: str) -> datetime | None:
    """Consulta a data da mensagem de teste no Gmail com autorização delegada do usuário."""
    token = _adquirir_token_google(client_id, client_secret, prompt="select_account")
    listagem = _requisitar_gmail(
        URL_GMAIL_MENSAGENS,
        token,
        {"q": f'subject:"{ASSUNTO_TESTE}"', "maxResults": 5},
    )
    mensagens = listagem.get("messages") or []
    if not isinstance(mensagens, list):
        raise RuntimeError("A Gmail API retornou dados inesperados no teste.")

    for item in mensagens:
        msg_id = item.get("id") if isinstance(item, dict) else None
        if not msg_id:
            continue
        detalhe = _requisitar_gmail(
            f"{URL_GMAIL_MENSAGENS}/{msg_id}",
            token,
            {"format": "metadata", "metadataHeaders": "Subject"},
        )
        assunto = _cabecalho(detalhe.get("payload") or {}, "Subject").strip()
        if assunto == ASSUNTO_TESTE:
            try:
                return _data_interna_utc(detalhe)
            except (KeyError, TypeError, ValueError):
                raise RuntimeError("A Gmail API retornou data inesperada no teste.") from None
    return None
