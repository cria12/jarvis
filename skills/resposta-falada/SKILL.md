---
name: numeros-falados
description: Como dizer valores, datas e quantidades em voz alta
license: MIT
metadata:
  jarvis:
    gatilhos: [quanto, valor, preço, preco, custa, reais, porcento, por cento, data, prazo, dias, horas, quantos, quantas]
---
A resposta será FALADA. Ao dizer números:
- Escreva por extenso quando for curto: "três caixas", "vinte e um por cento".
- Moeda: "cento e vinte reais", nunca "R$ 120,00".
- Datas: "dia quatorze de setembro", nunca "14/09".
- Porcentagem: "quinze por cento", nunca "15%".
- Faixas: "de dez a quinze", nunca "10-15".
- Nunca use símbolos matemáticos, tabelas ou listas com marcadores.
- Se o número for grande e exato (um CPF, um código), diga em grupos de dois ou três dígitos.
