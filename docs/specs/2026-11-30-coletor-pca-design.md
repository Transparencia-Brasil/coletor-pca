# Coletor de Planos de Contratações Anuais

Data: 2026-11-30. Status: implementado.

## Objetivo

Baixar, para um ano informado, os Planos de Contratações Anuais (PCA) publicados no PNCP
e salvá-los exatamente como vieram, para uso no repositório `medicamentos-fdcc`. Lá, a
task `coleta-pca` coleta os órgãos do governo do DF, e um notebook filtra a Secretaria de
Saúde e compara o PNCP com o Portal de Compras do DF.

## Fonte

`GET https://pncp.gov.br/api/pncp/v1/orgaos/{cnpj}/pca/{ano}/csv`: um CSV com os planos de
todas as unidades do órgão no ano.

O pedido era coletar todos os órgãos. O PNCP não oferece isso: não há arquivo nacional
de PCA, o repositório de dados abertos da SEGES só tem compras, itens e resultados, e a
consulta nacional por data de atualização respondeu 500 em todas as tentativas. Ficou
decidido coletar todos os órgãos do GDF, com a lista de CNPJs mantida pelo
`medicamentos-fdcc`.

O Portal de Compras do DF (`portal.compras.df.gov.br/catalogo/pca`) também publica o PCA,
mas os dados são os mesmos do PNCP (conferidos item a item para a Secretaria de Saúde em
2024, 2025 e 2026), e a consulta devolve uma tabela HTML com menos colunas. Por isso não
entra no coletor; o notebook do `medicamentos-fdcc` a usa só para comparação.

## Decisões

- O coletor recebe CNPJs por `--cnpj` (repetível) e por `--cnpjs-arquivo`, um por linha,
  com `#` para comentários. A lista de órgãos é de quem chama, não do coletor.
- Um arquivo por órgão, `{AAAAMMDD}_{HHMMSS}_pca_{ano}_{cnpj}.csv`, em `--pasta-saida` ou
  em `outputs/{ano}/`.
- 404 é órgão sem PCA no ano, não falha. A falha de um órgão não interrompe os
  seguintes; o código de saída é 1 se algum falhou e 2 se nenhum tem PCA no ano.
- A resposta não tem `Content-Length` nem `Last-Modified`. Em vez de conferir se é um
  ZIP, como os outros coletores, o coletor confere se o conteúdo começa pelo cabeçalho do
  CSV do PCA (`Unidade Responsável;`, com ou sem BOM).
- O resto segue o `coletor-arp`: `.part` com troca atômica, pasta criada só depois da
  resposta 200, destinos conferidos antes do primeiro download, retentativas para falhas
  transitórias e pedido sem compressão.
- O CSV é salvo com as quebras de linha sem aspas que vêm da fonte; juntá-las é tarefa de
  quem lê.
