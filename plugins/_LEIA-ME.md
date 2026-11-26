# Plugins do JARVIS

Um arquivo `.py` nesta pasta = uma ferramenta nova, disponível para o modelo
chamar, sem tocar em nenhuma linha do núcleo.

## O contrato

```python
NOME = "meu_comando"              # como o modelo vai chamá-la
DESCRICAO = "o que ela faz"       # uma linha; é o que o modelo lê para decidir
CAPACIDADE = "buscar_web"         # tem de existir em core/seguranca.py
PARAMETROS = {                    # JSON Schema das propriedades
    "texto": {"type": "string", "description": "..."},
}
OBRIGATORIOS = ["texto"]          # opcional

def executar(argumentos: dict) -> dict:
    return {"ok": True, "texto": "resposta falada"}
```

## Regras

1. **A capacidade não é sua para inventar.** Ela precisa existir no registro
   de `core/seguranca.py`. Um plugin não pode se auto-conceder permissão — se
   pudesse, o Modo PC Seguro não valeria nada.
2. **O nome não pode colidir** com uma ferramenta nativa.
3. **Arquivos começando com `_`** são ignorados: use-os para código auxiliar.
4. **Um plugin quebrado não derruba o JARVIS.** Ele aparece na aba APPS do
   painel, com o motivo, e o resto continua funcionando.

## Sem sandbox

Um plugin roda com os mesmos poderes do processo. Esta pasta é tão confiável
quanto o próprio código: adicionar um plugin é editar o JARVIS, não instalar
um aplicativo. Não coloque aqui nada que você não leu.
