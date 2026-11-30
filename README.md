# coletor-pca

Baixa os Planos de Contratações Anuais (PCA) publicados no Portal Nacional de
Contratações Públicas (PNCP), um CSV por órgão, e os salva exatamente como foram
recebidos. O conteúdo não é filtrado nem reescrito: tratamento, recortes (como o
dos medicamentos) e cruzamentos ficam no repositório `medicamentos-fdcc`.

Criado a partir do [python-template-tb](https://github.com/Transparencia-Brasil/python-template-tb).

## Fonte e abrangência

- API do PNCP: `GET https://pncp.gov.br/api/pncp/v1/orgaos/{cnpj}/pca/{ano}/csv`,
  que devolve num só CSV os planos de todas as unidades do órgão no ano. É o
  mesmo arquivo do botão de download da página do PCA no PNCP.
- **O PCA só sai órgão por órgão.** O PNCP não publica um arquivo com todos os
  órgãos, e o repositório de dados abertos da SEGES não tem PCA. A consulta
  nacional da API (`/api/consulta/v1/pca/atualizacao`) respondeu 500 em todas as
  tentativas, em 30/11/2026. Por isso o coletor recebe a lista de CNPJs.

Pontos verificados na fonte em 30/11/2026:

- **Respostas:** 200 com o CSV; 404 quando o órgão não tem PCA cadastrado no ano
  (`Nenhum Plano de Contratações Anual cadastrado para o ano informado.`); 400
  para CNPJ inválido.
- **O ano é o do PCA, não o das compras.** O PCA "2024" da Secretaria de Saúde do
  DF, publicado em 13/12/2024, tem todas as datas desejadas em 2025; o "2025",
  em 2026. O Portal de Compras do DF usa o mesmo rótulo ("Exercício 2024").
- **Formato:** CSV em UTF-8 com BOM, separado por `;`, com 20 colunas e o nome
  delas na primeira linha. Descrições longas trazem quebras de linha **sem
  aspas**, então uma leitura comum de CSV parte esses registros; quem lê precisa
  juntar as linhas até completar 20 campos.
- **Sem versão:** a resposta não traz `Last-Modified` nem `Content-Length`. O
  `Content-Disposition` traz o CNPJ, o nome do órgão e o ano, e aparece no log.
- **Tamanho:** o da Secretaria de Saúde do DF de 2025 tem 3,3 MB, em cerca de
  1 segundo.

## Instalação

Requer Python **3.10 ou superior**. Na raiz do repositório:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

No Linux/macOS, ative o ambiente com `source .venv/bin/activate`. Use `python3`
no lugar de `python` se necessário.

## Execução

```powershell
python src/coletores/coleta_pca.py --ano 2025 --cnpj 00394700000108
```

`--ano` é obrigatório e tem quatro dígitos. Os órgãos vêm de `--cnpj`, que pode
ser repetido, ou de `--cnpjs-arquivo`, um arquivo de texto com um CNPJ por linha
(os dois podem ser usados juntos). No arquivo, linhas vazias são ignoradas e `#`
inicia um comentário, o que permite anotar o nome do órgão:

```text
# Órgãos do GDF
00394700000108  # Secretaria de Estado de Saúde
37.115.482/0001-35  # Polícia Civil
```

O CNPJ pode vir com ou sem pontuação; repetidos são baixados uma vez só.

Para executar pelo Bash, de qualquer diretório, use os mesmos argumentos:

```bash
bash src/coletores/run-coleta-pca.sh --ano 2025 --cnpjs-arquivo cnpjs.txt
```

O wrapper usa o Python do `.venv` do repositório quando ele existe; caso
contrário, usa `python3` ou `python` do sistema. Funciona no Git Bash e no WSL.

## Saída

Cada órgão com PCA gera um arquivo novo em `outputs/{ano}/`, na raiz do
repositório, qualquer que seja o diretório de execução. A pasta é ignorada pelo
Git.

```text
outputs/{ano}/{AAAAMMDD}_{HHMMSS}_pca_{ano}_{cnpj}.csv
```

A data e a hora são as do início da execução, no horário local, iguais em todos
os arquivos da execução, e indicam quando foram baixados, não a versão dos
dados. Downloads anteriores nunca são substituídos: as cópias se acumulam até
serem removidas manualmente.

Os órgãos são baixados um de cada vez. Órgão sem PCA no ano (404) não é falha:
aparece no log e no resumo final. A falha de um órgão não interrompe os
seguintes. O log termina com um resumo: quantos foram salvos, quais não têm PCA
e quais falharam.

### Escolher a pasta de saída

O parâmetro opcional `--pasta-saida` troca a pasta `outputs/{ano}/` por outra,
o que permite a outro repositório decidir onde os arquivos ficam. Os nomes
continuam automáticos:

```bash
bash /caminho/para/coletor-pca/src/coletores/run-coleta-pca.sh \
  --ano 2025 --cnpjs-arquivo cnpjs.txt --pasta-saida tasks/coleta-pca/outputs/2025
```

Uma pasta relativa é resolvida a partir do diretório de onde o comando é
executado. Se algum dos arquivos de destino já existir, a coleta é recusada com
código 2, sem acessar a fonte.

O download é feito em streaming para um arquivo `.part` na mesma pasta. O nome
final só é usado depois que o arquivo chega inteiro (conferido com o
`Content-Length`, quando enviado) e começa pelo cabeçalho do CSV do PCA
(`Unidade Responsável;`), o que barra uma página de erro servida com 200. Em
caso de falha, o `.part` é removido. Os arquivos são pedidos sem compressão
(`Accept-Encoding: identity`), para que o conteúdo salvo seja exatamente o
publicado.

## Códigos de saída

| Código | Situação |
| --- | --- |
| **0** | Todos os órgãos foram salvos ou não têm PCA no ano, com ao menos um salvo. |
| **1** | Algum órgão falhou: rede, HTTP diferente de 200, 400 e 404, CNPJ recusado pela fonte (400), download incompleto, conteúdo inesperado ou erro de escrita. Os demais são baixados mesmo assim. |
| **2** | Argumento ou configuração inválidos, destino já existente ou nenhum dos órgãos com PCA no ano. |

## Configuração

As variáveis podem ser definidas no ambiente ou num `.env` na raiz do
repositório, usando `.env.example` como referência. O ambiente tem precedência.

| Variável | Padrão | Descrição |
| --- | --- | --- |
| `PNCP_API_URL` | `https://pncp.gov.br/api/pncp` | API do PNCP, HTTP(S), sem query ou fragmento. |
| `DOWNLOAD_TIMEOUT_SECONDS` | `60` | Timeout positivo, por tentativa, para conectar e entre leituras da resposta. |

Falhas de conexão e respostas HTTP **429, 500, 502, 503 e 504** são repetidas
até oito vezes, com espera crescente de fator 2 e respeito ao cabeçalho
`Retry-After`.

## Testes

```powershell
python -m unittest discover -s tests -v
```

Os testes usam um servidor HTTP local e não acessam a fonte. Cobrem a
preservação byte a byte do CSV, a URL e o destino de cada órgão, a leitura de
CNPJs por argumento e por arquivo (com comentários, pontuação e repetidos), o
nome do órgão no `Content-Disposition`, 404 como órgão sem PCA (sem deixar pasta
vazia), 400 e outros status, download truncado, conteúdo que não é o CSV do PCA,
falha de um órgão sem interromper os seguintes, nenhum órgão com PCA,
retentativa após 503, validação do ano, do CNPJ e da configuração,
`--pasta-saida` absoluta e relativa, destino já ocupado e o wrapper Bash chamado
de outro diretório.
