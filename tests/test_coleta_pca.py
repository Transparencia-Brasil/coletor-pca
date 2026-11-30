"""Testes do coletor de PCA, sem acesso ao PNCP."""

import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import requests

from src.coletores import coleta_pca as coletor

RAIZ = Path(__file__).resolve().parents[1]
MOMENTO = datetime(2026, 11, 30, 16, 45, 0)
SES = "00394700000108"
PCDF = "37115482000135"
SEM = "00394601000126"


def csv_exemplo(nome):
    """CSV pequeno com a estrutura do publicado: UTF-8 com BOM, ';' e quebra de linha sem aspas."""
    return ('\ufeffUnidade Responsável;UASG;Id do item no PCA;Descrição do Item\r\n'
            f'{nome};17102;77205;CEPA PADRÃO\r\nCARACTERÍSTICA ADICIONAL: LIOFILIZADO\r\n').encode("utf-8")


CSV_SES = csv_exemplo("Secretaria de Estado de Saúde do Distrito Federal")
CSV_PCDF = csv_exemplo("Polícia Civil do Distrito Federal")
NAO_TEM = b'{"status":"404","message":"Nenhum Plano de Contrata\xc3\xa7\xc3\xb5es Anual cadastrado"}'


def resposta(status=200, corpo=CSV_SES, cabecalhos=None, content_length=False):
    """Descreve uma resposta do servidor local.

    content_length=False omite o cabeçalho, como faz o PNCP; None declara o
    tamanho real do corpo; um inteiro declara esse valor, mesmo que diferente.
    """
    return {"status": status, "corpo": corpo, "cabecalhos": cabecalhos or {},
            "content_length": content_length}


def caminho(cnpj, ano="2025"):
    return f"/api/v1/orgaos/{cnpj}/pca/{ano}/csv"


class ServidorLocal:
    """Servidor HTTP em thread.

    Responde pelo caminho pedido, se houver resposta para ele em por_caminho;
    senão, pela fila de respostas, repetindo a última quando ela acaba. Usa
    HTTP/1.0, então cada resposta fecha a conexão, o que permite corpos menores
    que o tamanho declarado.
    """

    def __init__(self):
        self.respostas = [resposta()]
        self.por_caminho = {}
        self.caminhos = []
        self.cabecalhos_recebidos = []
        servidor = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                servidor.caminhos.append(self.path)
                servidor.cabecalhos_recebidos.append(dict(self.headers))
                if self.path in servidor.por_caminho:
                    fila = servidor.por_caminho[self.path]
                else:
                    fila = servidor.respostas
                atual = fila.pop(0) if len(fila) > 1 else fila[0]
                self.send_response(atual["status"])
                for nome, valor in atual["cabecalhos"].items():
                    self.send_header(nome, valor)
                if atual["content_length"] is None:
                    self.send_header("Content-Length", str(len(atual["corpo"])))
                elif atual["content_length"] is not False:
                    self.send_header("Content-Length", str(atual["content_length"]))
                self.end_headers()
                self.wfile.write(atual["corpo"])

            def log_message(self, *args):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}/api"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def fecha(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join()


class ComServidor(unittest.TestCase):
    """Base para testes que usam o servidor local e uma pasta temporária."""

    def setUp(self):
        self.servidor = ServidorLocal()
        self.addCleanup(self.servidor.fecha)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.pasta = Path(tmp.name)
        self.destino = self.pasta / "pca.csv"
        self.part = self.destino.with_name(self.destino.name + ".part")
        self.url = coletor.url_csv(coletor.Configuracao(self.servidor.base, 5.0), SES, "2025")


class TestConfiguracao(unittest.TestCase):
    def configuracao_com(self, valores):
        """Lê a configuração com o ambiente isolado e sem ler o .env local."""
        with patch.dict(os.environ, valores, clear=True), patch.object(coletor, "load_dotenv"):
            return coletor.configuracao()

    def test_url_do_csv(self):
        config = coletor.Configuracao("https://pncp.gov.br/api/pncp", 60.0)
        self.assertEqual(coletor.url_csv(config, SES, "2025"),
                         "https://pncp.gov.br/api/pncp/v1/orgaos/00394700000108/pca/2025/csv")

    def test_padroes(self):
        config = self.configuracao_com({})
        self.assertEqual(config.url_base, "https://pncp.gov.br/api/pncp")
        self.assertEqual(config.timeout, 60.0)

    def test_ambiente_tem_precedencia_e_barra_final_removida(self):
        config = self.configuracao_com({"PNCP_API_URL": "http://127.0.0.1:8000/api/",
                                        "DOWNLOAD_TIMEOUT_SECONDS": "5"})
        self.assertEqual(config.url_base, "http://127.0.0.1:8000/api")
        self.assertEqual(config.timeout, 5.0)

    def test_configuracao_invalida(self):
        for valores in (
            {"PNCP_API_URL": "ftp://pncp.gov.br/api/pncp"},
            {"PNCP_API_URL": "https://pncp.gov.br/api/pncp?a=1"},
            {"DOWNLOAD_TIMEOUT_SECONDS": "abc"},
            {"DOWNLOAD_TIMEOUT_SECONDS": "0"},
            {"DOWNLOAD_TIMEOUT_SECONDS": "inf"},
        ):
            with self.subTest(valores=valores), self.assertRaises(ValueError):
                self.configuracao_com(valores)

    def test_destino_com_data_hora_ano_e_cnpj(self):
        self.assertEqual(coletor.destino_arquivo(Path("saida"), SES, "2025", MOMENTO),
                         Path("saida") / "20261130_164500_pca_2025_00394700000108.csv")

    def test_nome_na_fonte(self):
        self.assertEqual(
            coletor.nome_na_fonte('attachment; filename="00394700000108 - SECRETARIA DE SAUDE - 2025.csv"'),
            "00394700000108 - SECRETARIA DE SAUDE - 2025.csv")
        self.assertIsNone(coletor.nome_na_fonte(None))
        self.assertIsNone(coletor.nome_na_fonte("attachment"))


class TestCnpjs(unittest.TestCase):
    def test_normaliza_com_e_sem_pontuacao(self):
        self.assertEqual(coletor.normaliza_cnpj("00.394.700/0001-08"), SES)
        self.assertEqual(coletor.normaliza_cnpj(f" {SES} "), SES)

    def test_cnpj_invalido(self):
        for texto in ("0039470000010", "003947000001089", "0039470000010a", "００３９４７００００01０8", ""):
            with self.subTest(texto=texto), self.assertRaises(ValueError):
                coletor.normaliza_cnpj(texto)

    def test_arquivo_com_comentarios_e_linhas_vazias(self):
        with tempfile.TemporaryDirectory() as tmp:
            arquivo = Path(tmp) / "cnpjs.txt"
            arquivo.write_text(f"# órgãos do GDF\n\n{SES}  # Secretaria de Saúde\n37.115.482/0001-35\n",
                               encoding="utf-8")
            self.assertEqual(coletor.le_cnpjs_arquivo(arquivo), [SES, PCDF])

    def test_arquivo_com_linha_invalida_indica_a_linha(self):
        with tempfile.TemporaryDirectory() as tmp:
            arquivo = Path(tmp) / "cnpjs.txt"
            arquivo.write_text(f"{SES}\nSecretaria de Saúde\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "linha 2"):
                coletor.le_cnpjs_arquivo(arquivo)


class TestArgumentos(unittest.TestCase):
    def test_cnpj_repetido_e_arquivo_sem_duplicatas(self):
        with tempfile.TemporaryDirectory() as tmp:
            arquivo = Path(tmp) / "cnpjs.txt"
            arquivo.write_text(f"{PCDF}\n{SES}\n", encoding="utf-8")
            self.assertEqual(
                coletor.le_argumentos(["--ano", "2025", "--cnpj", SES, "--cnpjs-arquivo", str(arquivo),
                                       "--pasta-saida", "x"]),
                ("2025", [SES, PCDF], Path("x")),
            )

    def test_argumentos_invalidos(self):
        for argv in (["--ano", "25", "--cnpj", SES], ["--ano", "２０２５", "--cnpj", SES],
                     ["--ano", "2025"], ["--cnpj", SES], ["--ano", "2025", "--cnpj", "123"],
                     ["--ano", "2025", "--cnpjs-arquivo", "nao-existe.txt"],
                     ["--ano", "2025", "--cnpj", SES, "--mes", "07"]):
            with self.subTest(argv=argv), patch("sys.stderr"), self.assertRaises(SystemExit) as erro:
                coletor.le_argumentos(argv)
            self.assertEqual(erro.exception.code, 2)


class TestDownload(ComServidor):
    def baixa(self):
        with coletor.sessao_http() as sessao:
            return coletor.baixa_csv(sessao, self.url, self.destino, 5.0)

    def test_conteudo_identico_byte_a_byte(self):
        disposicao = f'attachment; filename="{SES} - DISTRITO FEDERAL SECRETARIA DE SAUDE - 2025.csv"'
        self.servidor.respostas = [resposta(cabecalhos={"Content-Disposition": disposicao})]
        download = self.baixa()
        self.assertEqual(self.destino.read_bytes(), CSV_SES)
        self.assertEqual(download.bytes_gravados, len(CSV_SES))
        self.assertEqual(download.nome_na_fonte, f"{SES} - DISTRITO FEDERAL SECRETARIA DE SAUDE - 2025.csv")
        self.assertEqual(self.servidor.caminhos, [caminho(SES)])
        self.assertFalse(self.part.exists())

    def test_pede_conteudo_sem_compressao(self):
        self.baixa()
        self.assertEqual(self.servidor.cabecalhos_recebidos[0].get("Accept-Encoding"), "identity")

    def test_corpo_maior_que_um_bloco_e_sem_bom(self):
        corpo = CSV_SES.removeprefix(b"\xef\xbb\xbf")
        self.servidor.respostas = [resposta(corpo=corpo)]
        with patch.object(coletor, "TAMANHO_BLOCO", 7):
            self.baixa()
        self.assertEqual(self.destino.read_bytes(), corpo)

    def test_com_content_length(self):
        self.servidor.respostas = [resposta(content_length=None)]
        self.baixa()
        self.assertEqual(self.destino.read_bytes(), CSV_SES)

    def test_404_e_sem_plano_e_nao_deixa_pasta(self):
        self.destino = self.pasta / "2025" / "pca.csv"
        self.servidor.respostas = [resposta(status=404, corpo=NAO_TEM)]
        with self.assertRaises(coletor.SemPlano):
            self.baixa()
        self.assertFalse(self.destino.parent.exists())

    def test_400_e_cnpj_recusado(self):
        self.servidor.respostas = [resposta(status=400, corpo=b'{"erros":[{"mensagem":"CNPJ inv"}]}')]
        with self.assertRaisesRegex(coletor.CnpjRecusado, "CNPJ inv"):
            self.baixa()
        self.assertFalse(self.destino.exists())

    def test_status_nao_200(self):
        self.servidor.respostas = [resposta(status=403, corpo=b"")]
        with self.assertRaises(requests.HTTPError):
            self.baixa()
        self.assertFalse(self.destino.exists())

    def test_truncado(self):
        self.servidor.respostas = [resposta(content_length=len(CSV_SES) + 100)]
        with self.assertRaises((coletor.DownloadIncompleto, requests.RequestException)):
            self.baixa()
        self.assertFalse(self.destino.exists())
        self.assertFalse(self.part.exists())

    def test_conteudo_que_nao_e_o_csv_do_pca(self):
        # Uma página de erro ou um JSON servidos com 200 não podem virar CSV na pasta de saída.
        for corpo in (b"<html>erro</html>", b'{"data":[]}', b""):
            with self.subTest(corpo=corpo):
                self.servidor.respostas = [resposta(corpo=corpo)]
                with self.assertRaises(coletor.ConteudoInesperado):
                    self.baixa()
                self.assertFalse(self.destino.exists())
                self.assertFalse(self.part.exists())

    def test_retentativa_503(self):
        self.servidor.respostas = [resposta(status=503, corpo=b""), resposta()]
        self.baixa()  # a primeira retentativa do urllib3 não espera
        self.assertEqual(self.destino.read_bytes(), CSV_SES)
        self.assertEqual(len(self.servidor.caminhos), 2)


class TestMain(ComServidor):
    def setUp(self):
        super().setUp()
        for contexto in (
            patch.dict(os.environ, {"PNCP_API_URL": self.servidor.base, "DOWNLOAD_TIMEOUT_SECONDS": "5"}),
            patch.object(coletor, "PASTA_SAIDA", self.pasta),
            patch.object(coletor, "datetime", wraps=datetime),
        ):
            contexto.start()
            self.addCleanup(contexto.stop)
        coletor.datetime.now.return_value = MOMENTO
        self.servidor.por_caminho = {
            caminho(SES): [resposta(corpo=CSV_SES)],
            caminho(PCDF): [resposta(corpo=CSV_PCDF)],
            caminho(SEM): [resposta(status=404, corpo=NAO_TEM)],
        }
        # Caminhos esperados escritos por extenso, sem usar destino_arquivo().
        self.ses = self.pasta / "2025" / "20261130_164500_pca_2025_00394700000108.csv"
        self.pcdf = self.pasta / "2025" / "20261130_164500_pca_2025_37115482000135.csv"
        self.sem = self.pasta / "2025" / "20261130_164500_pca_2025_00394601000126.csv"

    def executa(self, *argumentos):
        """Roda main() e devolve o código de saída e as mensagens registradas."""
        with self.assertLogs("coleta_pca", level="INFO") as log:
            codigo = coletor.main(list(argumentos))
        return codigo, "\n".join(log.output)

    def test_main_baixa_um_csv_por_orgao_e_registra_sem_plano(self):
        codigo, log = self.executa("--ano", "2025", "--cnpj", SES, "--cnpj", SEM, "--cnpj", PCDF)
        self.assertEqual(codigo, 0)
        self.assertEqual(self.ses.read_bytes(), CSV_SES)
        self.assertEqual(self.pcdf.read_bytes(), CSV_PCDF)
        self.assertFalse(self.sem.exists())
        self.assertEqual(self.servidor.caminhos, [caminho(SES), caminho(SEM), caminho(PCDF)])
        self.assertIn(f"{SEM}: sem PCA cadastrado para 2025", log)
        self.assertIn("Resumo: 2 salvos, 1 sem PCA, 0 com falha", log)

    def test_main_falha_de_um_orgao_nao_interrompe_os_seguintes(self):
        self.servidor.por_caminho[caminho(SES)] = [resposta(corpo=b"<html>erro</html>")]
        codigo, log = self.executa("--ano", "2025", "--cnpj", SES, "--cnpj", PCDF)
        self.assertEqual(codigo, 1)
        self.assertFalse(self.ses.exists())
        self.assertEqual(self.pcdf.read_bytes(), CSV_PCDF)
        self.assertIn(f"Com falha: {SES}", log)

    def test_main_cnpj_recusado_pela_fonte_e_falha(self):
        self.servidor.por_caminho[caminho(SES)] = [resposta(status=400, corpo=b'{"erros":[]}')]
        codigo, _ = self.executa("--ano", "2025", "--cnpj", SES)
        self.assertEqual(codigo, 1)

    def test_main_nenhum_orgao_com_plano_sai_com_2(self):
        codigo, log = self.executa("--ano", "2025", "--cnpj", SEM)
        self.assertEqual(codigo, 2)
        self.assertIn("Nenhum dos órgãos tem PCA cadastrado para 2025", log)
        self.assertFalse((self.pasta / "2025").exists())

    def test_main_destino_existente_recusado_antes_de_baixar(self):
        self.pcdf.parent.mkdir(parents=True)
        self.pcdf.write_bytes(b"antigo")
        codigo, log = self.executa("--ano", "2025", "--cnpj", SES, "--cnpj", PCDF)
        self.assertEqual(codigo, 2)
        self.assertEqual(self.pcdf.read_bytes(), b"antigo")
        self.assertFalse(self.ses.exists())
        self.assertEqual(self.servidor.caminhos, [])
        self.assertIn(str(self.pcdf), log)

    def test_main_pasta_saida_absoluta(self):
        pasta = self.pasta / "outra"
        codigo, _ = self.executa("--ano", "2025", "--cnpj", SES, "--pasta-saida", str(pasta))
        self.assertEqual(codigo, 0)
        self.assertEqual((pasta / "20261130_164500_pca_2025_00394700000108.csv").read_bytes(), CSV_SES)
        self.assertFalse((self.pasta / "2025").exists())

    def test_main_pasta_saida_relativa_ao_diretorio_de_execucao(self):
        with tempfile.TemporaryDirectory() as tmp:
            diretorio_anterior = os.getcwd()
            os.chdir(tmp)
            try:
                codigo, _ = self.executa("--ano", "2025", "--cnpj", SES, "--pasta-saida", "dados")
            finally:
                os.chdir(diretorio_anterior)
            self.assertEqual(codigo, 0)
            self.assertEqual((Path(tmp) / "dados" / "20261130_164500_pca_2025_00394700000108.csv").read_bytes(),
                             CSV_SES)

    def test_main_argumentos_invalidos_nao_acessam_a_fonte(self):
        with patch("sys.stderr"), self.assertRaises(SystemExit) as erro:
            coletor.main(["--ano", "2025", "--cnpj", "123"])
        self.assertEqual(erro.exception.code, 2)
        self.assertEqual(self.servidor.caminhos, [])

    def test_main_configuracao_invalida(self):
        with patch.dict(os.environ, {"PNCP_API_URL": "https://pncp.gov.br/api?a=1"}):
            codigo, log = self.executa("--ano", "2025", "--cnpj", SES)
        self.assertEqual(codigo, 2)
        self.assertIn("PNCP_API_URL", log)
        self.assertEqual(self.servidor.caminhos, [])


def bash_compativel():
    """Retorna um bash que aceite caminhos do Windows, ou None.

    No Windows, o primeiro bash do PATH costuma ser o do WSL, que não entende
    caminhos como C:/...; usa-se o do Git for Windows.
    """
    if os.name != "nt":
        return shutil.which("bash")
    for pasta in (os.environ.get("ProgramFiles"), os.environ.get("ProgramW6432")):
        if pasta and (Path(pasta) / "Git" / "bin" / "bash.exe").exists():
            return str(Path(pasta) / "Git" / "bin" / "bash.exe")
    caminho_bash = shutil.which("bash")
    return caminho_bash if caminho_bash and "\\git\\" in caminho_bash.lower() else None


class TestWrapper(unittest.TestCase):
    @unittest.skipUnless(bash_compativel(), "bash compatível indisponível")
    def test_wrapper_de_outro_diretorio_com_pasta_e_lista_relativas(self):
        # Simula outro repositório chamando o wrapper com uma pasta e uma lista próprias.
        servidor = ServidorLocal()
        self.addCleanup(servidor.fecha)
        ambiente = {**os.environ, "PNCP_API_URL": servidor.base, "DOWNLOAD_TIMEOUT_SECONDS": "5"}
        ambiente.pop("PYTHONIOENCODING", None)
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "cnpjs.txt").write_text(f"{SES}  # Secretaria de Saúde\n", encoding="utf-8")
            processo = subprocess.run(
                [bash_compativel(), (RAIZ / "src" / "coletores" / "run-coleta-pca.sh").as_posix(),
                 "--ano", "2025", "--cnpjs-arquivo", "cnpjs.txt", "--pasta-saida", "outputs/2025"],
                cwd=tmp, env=ambiente, capture_output=True, text=True, encoding="utf-8", timeout=60,
            )
            self.assertEqual(processo.returncode, 0, processo.stdout + processo.stderr)
            salvos = list((Path(tmp) / "outputs" / "2025").iterdir())
            self.assertEqual(len(salvos), 1)
            self.assertRegex(salvos[0].name, r"^\d{8}_\d{6}_pca_2025_00394700000108\.csv$")
            self.assertEqual(salvos[0].read_bytes(), CSV_SES)
        self.assertEqual(servidor.caminhos, [caminho(SES)])


if __name__ == "__main__":
    unittest.main()
