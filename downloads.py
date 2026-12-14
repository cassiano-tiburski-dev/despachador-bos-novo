import os
import time
from contextlib import closing, contextmanager
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname


def pdf_local(link):
    if not link:
        return None
    caminho = Path(link)
    if not caminho.is_absolute():
        url = urlsplit(link)
        if url.scheme != "file" or url.netloc not in ("", "localhost"):
            return None
        caminho = Path(url2pathname(url.path))
    try:
        if caminho.suffix.lower() == ".pdf" and caminho.is_file() and caminho.stat().st_size:
            return str(caminho)
    except OSError:
        pass
    return None


def pdf_ja_baixado(conexao, numero_bo):
    with closing(conexao) as db:
        linha = db.execute("SELECT link_pdf FROM bos WHERE numero_bo=?", (numero_bo,)).fetchone()
    return pdf_local(linha[0]) if linha else None


def salvar_extracao_pdf(caminho, extrair, salvar):
    texto = (extrair(caminho) or "").strip()
    if len(texto) < 20:
        salvar("", caminho)
        print("PDF mantido no banco para nova tentativa de extração local.")
        return None
    return texto if salvar(texto, caminho) else None


def reservar_coleta(caminho_banco):
    """Impede coletas simultâneas no mesmo banco, inclusive pelas duas filas."""
    caminho = Path(caminho_banco).resolve()
    return reservar_arquivo(caminho.with_name(caminho.name + "-coleta.lock"))


@contextmanager
def reservar_arquivo(caminho):
    with caminho.open("a+b") as arquivo:
        try:
            if os.name == "nt":
                from msvcrt import LK_NBLCK, locking
                arquivo.seek(0)
                locking(arquivo.fileno(), LK_NBLCK, 1)
            else:
                from fcntl import LOCK_EX, LOCK_NB, flock
                flock(arquivo, LOCK_EX | LOCK_NB)
        except OSError:
            yield False
        else:
            yield True


def aguardar_pdf(pasta, anteriores, timeout=60):
    """A fotografia anterior ao clique inclui downloads que terminam imediatamente."""
    fim = time.monotonic() + timeout
    while time.monotonic() < fim:
        novos = [p for p in pasta.iterdir() if p.suffix.lower() == ".pdf" and p not in anteriores]
        if len(novos) > 1:
            print("Mais de um PDF novo. Confira a correspondência com o BO.")
            return None
        if novos and novos[0].stat().st_size:
            return str(novos[0])
        time.sleep(0.5)
    print("Download do PDF sem confirmação.")
    return None
