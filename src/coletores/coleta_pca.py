r"""Baixa os Planos de Contratações Anuais (PCA) publicados no PNCP, um CSV por órgão.

Uso, a partir de qualquer diretório:
    python src/coletores/coleta_pca.py --ano 2025 --cnpj 00394700000108
    python src/coletores/coleta_pca.py --ano 2025 --cnpjs-arquivo cnpjs.txt
    python src/coletores/coleta_pca.py --ano 2025 --cnpjs-arquivo cnpjs.txt --pasta-saida caminho/2025

Para cada CNPJ, pede ao PNCP o CSV com os planos de todas as unidades do órgão no
ano (GET /v1/orgaos/{cnpj}/pca/{ano}/csv) e o salva byte a byte como foi
recebido, em outputs/{ano}/, com a data e a hora do download e o CNPJ no nome.
Nada é filtrado ou reescrito.

O ano é o do PCA como o PNCP o registra, que costuma ser o ano em que o plano foi
elaborado: o PCA "2024" da Secretaria de Saúde do DF prevê compras para 2025.
"""

from __future__ import annotations

import argparse
import logging
import math
import os
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

import requests
from dotenv import load_dotenv
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

RAIZ_REPO = Path(__file__).resolve().parents[2]
PASTA_SAIDA = RAIZ_REPO / "outputs"
BASE_PADRAO = "https://pncp.gov.br/api/pncp"
TIMEOUT_PADRAO = "60"
TAMANHO_BLOCO = 1024 * 1024
# [0-9] em vez de \d, que também aceitaria dígitos Unicode como "２０２５".
PADRAO_ANO = re.compile(r"[0-9]{4}")
PADRAO_CNPJ = re.compile(r"[0-9]{14}")
# Início do CSV publicado (sem o BOM): a primeira coluna do cabeçalho.
INICIO_CSV = "Unidade Responsável;".encode("utf-8")
BOM = b"\xef\xbb\xbf"

log = logging.getLogger("coleta_pca")


@dataclass(frozen=True)
class Configuracao:
    """Parâmetros de acesso à API do PNCP.

    Attributes:
        url_base: URL da API do PNCP, sem barra final.
        timeout: Segundos de espera, por tentativa, para conectar e entre
            leituras sucessivas da resposta.
    """

    url_base: str
    timeout: float


@dataclass(frozen=True)
class Download:
    """Resumo de um download concluído.

    Attributes:
        bytes_gravados: Tamanho do arquivo salvo.
        nome_na_fonte: Nome sugerido pelo PNCP no Content-Disposition, que traz o
            CNPJ, o nome do órgão e o ano; None se não enviado.
    """

    bytes_gravados: int
    nome_na_fonte: str | None


class SemPlano(Exception):
    """O PNCP respondeu 404: o órgão não tem PCA cadastrado para o ano."""


class CnpjRecusado(Exception):
    """O PNCP respondeu 400, como faz para um CNPJ inválido."""


class DownloadIncompleto(Exception):
    """O total recebido difere do Content-Length declarado pela fonte."""


class ConteudoInesperado(Exception):
    """O conteúdo recebido não começa pelo cabeçalho do CSV do PCA."""


def configuracao() -> Configuracao:
    """Lê a configuração do ambiente e do .env da raiz do repositório.

    Variáveis já definidas no ambiente têm precedência sobre o .env.

    Raises:
        ValueError: Se a URL base não for HTTP(S) com host, ou tiver query ou
            fragmento, ou se o timeout não for um número positivo e finito.
    """
    load_dotenv(RAIZ_REPO / ".env", override=False)
    url_base = os.getenv("PNCP_API_URL", BASE_PADRAO).rstrip("/")
    url = urlsplit(url_base)
    if url.scheme not in ("https", "http") or not url.netloc or url.query or url.fragment:
        raise ValueError("PNCP_API_URL deve ser uma URL HTTP(S) sem query ou fragmento")
    try:
        timeout = float(os.getenv("DOWNLOAD_TIMEOUT_SECONDS", TIMEOUT_PADRAO))
    except ValueError as erro:
        raise ValueError("DOWNLOAD_TIMEOUT_SECONDS deve ser um número") from erro
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("DOWNLOAD_TIMEOUT_SECONDS deve ser positivo e finito")
    return Configuracao(url_base, timeout)


def valida_ano(texto: str) -> str:
    """Aceita somente quatro dígitos ASCII; usado como type do argparse."""
    if not PADRAO_ANO.fullmatch(texto):
        raise argparse.ArgumentTypeError(f"ano inválido: {texto!r}; use quatro dígitos, como 2025")
    return texto


def normaliza_cnpj(texto: str) -> str:
    """Tira pontos, barra e hífen e exige 14 dígitos ASCII.

    Os dígitos verificadores não são conferidos: o PNCP recusa um CNPJ inválido
    com 400, e esse erro aparece no log.

    Raises:
        ValueError: Se não sobrarem exatamente 14 dígitos.
    """
    cnpj = re.sub(r"[./-]", "", texto.strip())
    if not PADRAO_CNPJ.fullmatch(cnpj):
        raise ValueError(f"CNPJ inválido: {texto!r}; use 14 dígitos, com ou sem pontuação")
    return cnpj


def le_cnpjs_arquivo(caminho: Path) -> list[str]:
    """Lê um CNPJ por linha; ignora linhas vazias e o que vem depois de #.

    Assim a lista pode trazer o nome do órgão como comentário, como em
    "00394700000108  # Secretaria de Saúde".

    Raises:
        ValueError: Se uma linha tiver algo que não é CNPJ, com o número da linha.
        OSError: Se o arquivo não puder ser lido.
    """
    cnpjs = []
    for numero, linha in enumerate(caminho.read_text(encoding="utf-8-sig").splitlines(), start=1):
        conteudo = linha.split("#", 1)[0].strip()
        if not conteudo:
            continue
        try:
            cnpjs.append(normaliza_cnpj(conteudo))
        except ValueError as erro:
            raise ValueError(f"{caminho}, linha {numero}: {erro}") from None
    return cnpjs


def url_csv(config: Configuracao, cnpj: str, ano: str) -> str:
    """Monta a URL do CSV, como {url_base}/v1/orgaos/{cnpj}/pca/2025/csv."""
    return f"{config.url_base}/v1/orgaos/{cnpj}/pca/{ano}/csv"


def destino_arquivo(pasta: Path, cnpj: str, ano: str, momento: datetime) -> Path:
    """Monta o caminho local de um download, como {pasta}/20261130_164500_pca_2025_00394700000108.csv.

    O nome começa pela data e hora do download (horário local), para que a ordem
    alfabética seja a cronológica.
    """
    return pasta / f"{momento:%Y%m%d_%H%M%S}_pca_{ano}_{cnpj}.csv"


def nome_na_fonte(content_disposition: str | None) -> str | None:
    """Extrai o filename do Content-Disposition, se houver."""
    if not content_disposition:
        return None
    achado = re.search(r'filename="?([^";]+)"?', content_disposition)
    return achado.group(1).strip() if achado else None


def sessao_http() -> requests.Session:
    """Cria uma sessão que repete GETs com falhas transitórias.

    Repete até 8 vezes falhas de conexão e respostas 429, 500, 502, 503 e 504,
    com espera crescente de fator 2 e respeito ao cabeçalho Retry-After. Esgotadas
    as tentativas, a última resposta é devolvida para quem chamou tratar o status.
    """
    tentativas = Retry(
        total=8,
        backoff_factor=2,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("GET",),
        respect_retry_after_header=True,
        raise_on_status=False,
    )
    sessao = requests.Session()
    adaptador = HTTPAdapter(max_retries=tentativas)
    sessao.mount("https://", adaptador)
    sessao.mount("http://", adaptador)
    sessao.headers["User-Agent"] = "Transparencia-Brasil/coletor-pca"
    # Sem compressão de transporte: o arquivo salvo tem de ser o publicado.
    sessao.headers["Accept-Encoding"] = "identity"
    return sessao


def baixa_csv(sessao: requests.Session, url: str, destino: Path, timeout: float) -> Download:
    """Baixa a URL em streaming e publica o arquivo completo de forma atômica.

    O corpo é gravado num arquivo .part ao lado do destino e só recebe o nome
    final depois de chegar inteiro e de começar pelo cabeçalho do CSV do PCA.
    Em qualquer falha ou interrupção, o .part é removido.

    Raises:
        SemPlano: Se a fonte responder 404.
        CnpjRecusado: Se a fonte responder 400.
        requests.HTTPError: Para outro status diferente de 200.
        DownloadIncompleto: Se o total gravado diferir do Content-Length.
        ConteudoInesperado: Se o conteúdo não começar pelo cabeçalho esperado.
        requests.RequestException: Para falhas de conexão ou de leitura.
        OSError: Para falhas ao gravar o arquivo.
    """
    part = destino.with_name(destino.name + ".part")
    try:
        with sessao.get(url, stream=True, timeout=(timeout, timeout)) as resposta:
            if resposta.status_code == 404:
                raise SemPlano(url)
            if resposta.status_code == 400:
                raise CnpjRecusado(f"HTTP 400 em {url}: {resposta.text[:200]}")
            if resposta.status_code != 200:
                raise requests.HTTPError(f"HTTP {resposta.status_code} em {url}", response=resposta)
            # A pasta só é criada depois da resposta 200, para um 404 não deixar pasta vazia.
            destino.parent.mkdir(parents=True, exist_ok=True)
            cabecalho_tamanho = resposta.headers.get("Content-Length")
            content_length = int(cabecalho_tamanho) if cabecalho_tamanho is not None else None
            gravados = 0
            inicio = b""
            with part.open("wb") as saida:
                for bloco in resposta.iter_content(TAMANHO_BLOCO):
                    saida.write(bloco)
                    gravados += len(bloco)
                    if len(inicio) < 64:
                        inicio += bloco[:64]
            if content_length is not None and gravados != content_length:
                raise DownloadIncompleto(
                    f"recebidos {gravados} de {content_length} bytes declarados em {url}"
                )
            nome = nome_na_fonte(resposta.headers.get("Content-Disposition"))
        if not inicio.removeprefix(BOM).startswith(INICIO_CSV):
            raise ConteudoInesperado(f"o conteúdo recebido de {url} não começa pelo cabeçalho do PCA")
        part.replace(destino)
    finally:
        part.unlink(missing_ok=True)
    return Download(gravados, nome)


def le_argumentos(argv: list[str] | None = None) -> tuple[str, list[str], Path | None]:
    """Lê --ano, --cnpj, --cnpjs-arquivo e --pasta-saida.

    Returns:
        O ano, os CNPJs pedidos (sem repetição, na ordem em que aparecem: primeiro
        os de --cnpj, depois os do arquivo) e a pasta de saída, ou None se não
        informada. Argumentos inválidos encerram com código 2 pelo argparse.
    """
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--ano", required=True, type=valida_ano,
                        help="Ano do PCA com quatro dígitos (ex.: 2025).")
    parser.add_argument("--cnpj", action="append", default=[],
                        help="CNPJ do órgão; pode ser repetido.")
    parser.add_argument("--cnpjs-arquivo", type=Path,
                        help="Arquivo de texto com um CNPJ por linha; # inicia comentário.")
    parser.add_argument(
        "--pasta-saida", type=Path,
        help="Pasta onde gravar os CSVs, relativa ao diretório de execução se não for "
             "absoluta; sem ela, os arquivos vão para outputs/{ano}/. O nome é sempre automático.",
    )
    args = parser.parse_args(argv)
    try:
        cnpjs = [normaliza_cnpj(cnpj) for cnpj in args.cnpj]
        if args.cnpjs_arquivo is not None:
            cnpjs += le_cnpjs_arquivo(args.cnpjs_arquivo)
    except (ValueError, OSError) as erro:
        parser.error(str(erro))
    if not cnpjs:
        parser.error("informe ao menos um CNPJ, com --cnpj ou --cnpjs-arquivo")
    return args.ano, list(dict.fromkeys(cnpjs)), args.pasta_saida


def main(argv: list[str] | None = None) -> int:
    """Executa a coleta do ano pedido para cada CNPJ e devolve o código de saída.

    Os órgãos são baixados um de cada vez. A falha de um não interrompe os
    seguintes, e o que já foi salvo permanece. Órgão sem PCA no ano (404) não é
    falha: aparece no log e no resumo.

    Returns:
        0 quando todos os órgãos foram salvos ou não têm PCA no ano, com ao menos
        um salvo; 1 quando algum falhou (rede, HTTP diferente de 200, 400 e 404,
        CNPJ recusado pela fonte, download incompleto, conteúdo inesperado ou
        erro de escrita); 2 para configuração inválida, destino já existente ou
        quando nenhum órgão tem PCA no ano.
    """
    ano, cnpjs, pasta_saida = le_argumentos(argv)
    try:
        config = configuracao()
    except ValueError as erro:
        log.error("Configuração inválida: %s", erro)
        return 2

    pasta = pasta_saida.resolve() if pasta_saida is not None else PASTA_SAIDA / ano
    momento = datetime.now()
    destinos = {cnpj: destino_arquivo(pasta, cnpj, ano, momento) for cnpj in cnpjs}
    existentes = [str(destino) for destino in destinos.values() if destino.exists()]
    if existentes:
        log.error("%s já existe; nada foi baixado", ", ".join(existentes))
        return 2

    log.info("Ano %s: %d órgãos", ano, len(cnpjs))
    salvos, sem_plano, falhas = [], [], []
    with sessao_http() as sessao:
        for posicao, (cnpj, destino) in enumerate(destinos.items(), start=1):
            url = url_csv(config, cnpj, ano)
            inicio = time.monotonic()
            try:
                download = baixa_csv(sessao, url, destino, config.timeout)
            except SemPlano:
                log.info("[%d/%d] %s: sem PCA cadastrado para %s", posicao, len(cnpjs), cnpj, ano)
                sem_plano.append(cnpj)
                continue
            except (requests.RequestException, CnpjRecusado, DownloadIncompleto,
                    ConteudoInesperado, OSError) as erro:
                log.error("[%d/%d] %s: falha no download: %s", posicao, len(cnpjs), cnpj, erro)
                falhas.append(cnpj)
                continue
            log.info(
                "[%d/%d] %s: salvo em %s (%d bytes, %.1f s); na fonte: %s",
                posicao, len(cnpjs), cnpj, destino.name, download.bytes_gravados,
                time.monotonic() - inicio, download.nome_na_fonte or "nome não informado",
            )
            salvos.append(cnpj)

    log.info("Resumo: %d salvos, %d sem PCA, %d com falha", len(salvos), len(sem_plano), len(falhas))
    if sem_plano:
        log.info("Sem PCA em %s: %s", ano, ", ".join(sem_plano))
    if falhas:
        log.error("Com falha: %s", ", ".join(falhas))
        return 1
    if not salvos:
        log.error("Nenhum dos órgãos tem PCA cadastrado para %s", ano)
        return 2
    return 0


if __name__ == "__main__":
    # No Windows, a saída padrão seria cp1252, e os acentos chegariam quebrados ao log
    # de quem chama o coletor.
    sys.stdout.reconfigure(encoding="utf-8")
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stdout,
    )
    sys.exit(main())
