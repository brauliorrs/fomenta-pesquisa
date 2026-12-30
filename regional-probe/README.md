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
`REGIONAL_PILOT_BYPASS_SECRET` da proteção Vercel, a configurar somente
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

## Revalidação de evidências oficiais (extensão em HOLD)

A função `api/evidence.js` usa uma lista finita de chaves do manifesto,
sem aceitar URLs externas. A primeira homologação cobre somente o FAPESQ
33/2026, único registro aprovado de FAPERN/FAPESQ no livro editorial nesta
revisão. A proteção Vercel e a região gru1 foram preservadas. A consulta
sequencial verifica robots por origem, respeita crawl-delay (mínimo 1 s),
não segue redirecionamentos, não repete requisições e interrompe a origem
em falha de acesso/política/formato. Limites: 2 MiB por documento e 3 MiB
de bytes por lote; limite excedido mantém HOLD. Não envia credenciais aos
portais. Transmite bytes com SHA-256 de integridade, sem persistir seus
corpos nem aprovar editais. O cliente rejeita resposta incompleta, antiga,
de outra região, identidade divergente, tipo incorreto ou hash inválido.

`src/services/regional_editorial.py` é um transporte opcional, não um
validador paralelo. A aprovação continua exclusivamente em
`editorial_release.fingerprint` + `apply_releases` + `opportunity_gate`.
O SHA bruto dos PDFs já é o fingerprint oficial; para HTML, conserva-se
a normalização BeautifulSoup e lista de links, exatamente como antes.
A rota direta permanece padrão. Quando explicitamente habilitado, só
falhas de conexão inicial/DNS comprovadas permitem consultar a chave
regional correspondente. Não recorrer à região em HTTP 401/403/429,
qualquer outro status, redirecionamento, erro de TLS/proxy, timeout de
leitura ou conteúdo inesperado; uma falha não elegível interrompe
a alternativa para aquela fonte no lote. Um documento modificado nunca
aciona fallback por divergência de hash.

A integração editorial usa OIDC de curta duração pelo GitHub Actions,
sem secret estático no workflow. O teste de autenticação é separado da
ativação do bot: `REGIONAL_EDITORIAL_TEST_ENABLED=true` + execução manual
do monitor com entrada `editorial_shadow=true`, exclusivamente em main,
não habilitam `REGIONAL_EDITORIAL_ENABLED` nem escrevem no catálogo.

### Sequência controlada após homologação

A estabilidade de conectividade foi homologada em 30/12/2026 (PR #56 e
declaração no #57). O preview documental protegido continua fixado ao
deployment testado em gru1. Antes de qualquer habilitação, revisar o PR e
executar seus testes offline. O merge inicial, se autorizado, deve manter
`REGIONAL_EDITORIAL_ENABLED=false` (ou ausente).

1. No projeto Vercel **fomenta-fontes-probe**, Settings > Deployment
   Protection > Trusted Sources > External Services, cadastrar GitHub
   Actions exclusivamente para o repositório `brauliorrs/fomenta-pesquisa`,
   branch `main`, workflow `Monitor regional (piloto em HOLD)`, audiência
   personalizada `fomenta-regional-test`, destino **Preview**. Preservar
   Vercel Authentication. Não autorizar todo o usuário/organização.
2. Definir somente a variável GitHub `REGIONAL_EDITORIAL_TEST_ENABLED=true`
   e executar manualmente o monitor com `editorial_shadow=true` em main,
   após merge inerte e revisão. Exigir 3/3 fingerprints coincidentes.
   Falha de autenticação, política, acesso ou fingerprint não autoriza
   nova tentativa por chave estática ou fallback alternativo.
3. Após revisão do teste real, cadastrar regra OIDC independente para
   workflow `Bot Editais`, branch `main`, mesmo repositório e destino
   Preview, audiência `fomenta-regional-production`. Só então autorizar
   `REGIONAL_EDITORIAL_ENABLED=true` para coleta e rechecagem de
   publicação. O bot recusa execução de branch diferente de main.
4. Rollback: definir `REGIONAL_EDITORIAL_ENABLED=false` e remover a
   regra OIDC de produção se necessário; a rota compatível anterior e
   todos os bloqueios editoriais permanecem. Não alterar o monitor diário.

Não reutilizar credenciais temporárias, imprimir tokens, nem desativar
Deployment Protection. No caminho OIDC, falha do emissor é HOLD, sem
retorno à chave estática. A permissão `id-token: write` emite identidade
efêmera, e não autoriza acesso à Vercel sem a regra correspondente.
Cobertura de revalidação continua limitada ao FAPESQ 33/2026: FAPERN e
demais candidatos não podem ser promovidos com base no inventário.
Nenhuma regra, variável, credencial ou ativação é criada pelo código.

Live 28/12/2026 15:13:45 BRT: três respostas HTTP 200 (listagem, página e
PDF retificado FAPESQ 33/2026), robots HTTP 200, três fingerprints locais
iguais aos aprovados. Simulação em memória com o registro existente:
recheck de item ainda bloqueado = HOLD; coleta = aprovado; recheck
posterior = aprovado; PDF alterado = HOLD. Nenhuma alteração de prazo,
regra, catálogo ou publicação. Evidência sem corpos em
`docs/auditorias/2026-12-28-regional-revalidacao.json`.
Para ampliar a cobertura FAPERN/FAPESQ, cadastrar chaves exatas e revisadas
no manifesto a partir do livro editorial aprovado, testar e reimplantar
preview protegido; não introduzir proxy genérico nem aumentar o escopo
sem revisão. A automação de saúde anterior permanece no preview original
para manter a comparabilidade dos ciclos.
