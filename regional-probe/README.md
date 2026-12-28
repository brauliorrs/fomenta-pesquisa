# Coletor regional — piloto isolado

Projeto Vercel `fomenta-fontes-probe`, `gru1` (São Paulo), preview protegido.
O código de 28/12/2026 é mantido aqui para revisão e reprodutibilidade, não
para substituir os parsers do catálogo.

- Apenas os dois endereços públicos fixos de FAPERN e FAPESQ; sem URL fornecida
  pelo cliente, sem credenciais nos portais, sem redirecionamentos, sem retries.
- Consulta o robots.txt por domínio, respeita regras e atraso (abstém-se se
  exceder o limite do piloto); interrompe em restrições explícitas ou dúvida.
- Verifica região real, TLS, status, tamanho e hash da página. Extrai somente
  candidatos, sempre sem data de expiração e com pendência de revalidação.
- A listagem FAPERN usa o ano corrente no fuso America/Sao_Paulo. Paginação,
  ano anterior, pastas, documentos primários e retificações **não** são
  cobertos por este inventário inicial.
- O resultado não é cobertura completa, não altera o relatório do bot, não
  libera publicação e não demonstra inexistência de editais.

## Homologação e integração

Primeiro teste (28/12/2026 14:45:36 BRT): FAPERN HTTP 200, 7.444 ms, 21
links; FAPESQ HTTP 200, 209 ms, 17 links. Segundo teste (14:52:54): FAPERN
HTTP 200, 2.463 ms, 21 pastas; FAPESQ HTTP 200, 111 ms, 17 links. Inventário
sanitizado em `docs/auditorias/2026-12-28-regional-inventario.json`. Ambos
retornaram o mesmo hash de página em cada fonte. Dois testes no mesmo dia
contam como apenas um dia para homologação de estabilidade. Exigir três
dias consecutivos bem-sucedidos, com logs regionais novos, sem violação de
política. Se falhar, reiniciar a sequência. Não reclassificar o relatório
do coletor principal com base neste HTTP 200.

A automação diária separada está ativa às 14h55 BRT. Evidências no PR #56.
O workflow de PR testa somente o contrato. O workflow manual
`Monitor regional (piloto em HOLD)` exige a variável de autorização
`REGIONAL_PROBE_ENABLED=true` e o secret dedicado
`REGIONAL_PROBE_BYPASS_SECRET` da proteção Vercel, a configurar somente
após a homologação. Não reutilizar tokens de compartilhamento temporário.
Não desativar a proteção da implantação. O endpoint é fixado ao preview
testado; atualizar o pin após nova implantação validada. Nenhum secret ou
variável foi criado por esta PR. O resultado manual é um artefato, não
entrada de publicação. Não habilitar cron duplicado com o acompanhamento
externo.

A integração de produção exige ainda: coleta documental por fonte,
retificações, fase aberta, elegibilidade, datas e eventual horário oficiais,
deduplicação dos IDs e proteção editorial existente. Só usar a rota regional
para falhas de conectividade comprovadas, nunca para contornar login,
robots.txt, HTTP 403/429 ou bloqueio intencional. Examinar o escopo atual e
anterior, zero explícito e mudanças de estrutura antes de declarar
cobertura completa. Executar testes de integração e revisar artefatos antes
de qualquer merge/ativação para o Bot Editais.

## Triagem inicial

FAPESQ 32/2026: edital original oficial, seção 7, estabelece 06/11/2026 às
17h como fechamento das inscrições, apesar da denominação fluxo contínuo.
O público inclui pequenas empresas/startups/MEI/cooperativas da Paraíba,
conforme condições do edital. A publicação permanece bloqueada: não foi
confirmada prorrogação vigente. Fonte:
https://fapesq.rpp.br/editais/editais-2026/11_06_26-edital-no-32-2026-2013-secties-fapesq-pb-edital-de-fluxo-continuo-fapesq-e-unidades-embrapii.pdf

Todos os outros links ainda exigem triagem documental primária; treze
candidatos FAPESQ não tinham título no link listado. Não inferir prazo ou
título oficial pela URL, nem confundir resultado com inscrição aberta.
