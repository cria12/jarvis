# Skills do JARVIS

Uma skill é **conhecimento de como fazer**, em Markdown. Ela não executa nada:
quando a pergunta casa com os gatilhos dela, o texto entra no prompt e o
modelo segue as instruções com as ferramentas que já tem.

Diferença para `plugins/`: plugin é código que roda; skill é texto que ensina.

## Formato (padrão agentskills.io — o mesmo do OpenJarvis, Hermes e OpenClaw)

Uma pasta `skills/<nome>/SKILL.md`, ou um `skills/<nome>.md`:

```markdown
---
name: revisar-contrato
description: Como analisar cláusulas de um contrato de locação
license: MIT
metadata:
  jarvis:
    gatilhos: [contrato, locação, aluguel, cláusula, multa]
---
Ao analisar um contrato, faça nesta ordem:
1. Identifique as partes e o objeto.
2. ...
```

`name` e `description` são obrigatórios. `gatilhos` é nosso: sem ele, a skill
casa pelas palavras da `description`. Acentos e maiúsculas não importam.

## Regras

- A seleção é por palavra, **antes** do LLM: uma inferência extra custaria ~1 s
  no orçamento de voz. No máximo 2 skills por pergunta.
- Cada skill injeta até 2.500 caracteres. Escreva instruções, não tratados.
- Arquivos começando com `_` são ignorados.
- Uma skill quebrada aparece no `doutor` e na aba APPS com o motivo; as outras
  seguem funcionando.
