# Como contribuir

Este projeto está em **beta** e cada pessoa usa a corretora de um jeito. Relatos reais ajudam muito.

## Antes de publicar qualquer coisa
**Nunca** poste: API Key, API Secret, token do Telegram, prints com chaves, nem os arquivos
`livro_contabil_pbq.json` e `movimentos_externos_locais.json` sem revisar. Se uma chave vazou,
**apague-a na Binance e gere outra**.

## Relatar um erro
1. Rode `ferramentas/diagnostico_btc.py` (somente leitura; use chave só de leitura).
2. Abra uma *issue* usando o modelo "Relato de erro" e cole o relatório e a mensagem de "Recuperação do robô".
3. Diga como você usa a conta: cartão que paga em BTC, compras manuais, conversões, Earn, etc.

## Enviar código
- Faça um *fork*, crie uma branch e abra um *pull request* pequeno e focado.
- Rode `python tests/test_reserva_e_taxas.py` e acrescente testes para o que mudar.
- **Não remova** as validações de segurança (reserva coberta, lote identificado, limites, prevenção de ordens duplicadas).
- Mudanças que tocam ordens reais, taxas ou saldos precisam explicar o raciocínio e como foram testadas.
- Quer adicionar outra corretora? Abra uma issue antes para combinarmos o adaptador.
