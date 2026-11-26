"""O JARVIS a mandar o iPhone fazer coisas: ligar, abrir apps, tocar música.

Visto nos vídeos de 09/10: assistentes que desbloqueiam e controlam um
telemóvel Android por ADB. No iPhone a Apple não deixa nada disso a um
programa de fora — nem desbloquear, nem mexer em segundo plano. O que o iOS
deixa é o próprio atalho da Siri ABRIR UM ENDEREÇO: `tel:` liga, `spotify:`
abre o Spotify, `maps:` abre os Mapas. Então o JARVIS devolve, além da frase,
um endereço "abrir", e o atalho abre-o no iPhone (ação "Abrir URLs").

Só para pedidos que vêm do telemóvel: dito ao microfone do PC, "liga para o
Tiago" não tem iPhone nenhum onde abrir.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional
from urllib.parse import quote


@dataclass
class AcaoIphone:
    texto: str          # o que a Siri diz
    abrir: str = ""     # o endereço que o atalho abre ("" = nada a abrir)


# Apps com esquema de endereço conhecido. Chave: como se diz; valor: (nome
# bonito, esquema). Esquemas oficiais/estáveis das próprias apps.
APPS = {
    "spotify": ("Spotify", "spotify://"),
    "whatsapp": ("WhatsApp", "whatsapp://"),
    "instagram": ("Instagram", "instagram://"),
    "youtube": ("YouTube", "youtube://"),
    "netflix": ("Netflix", "nflx://"),
    "telegram": ("Telegram", "tg://"),
    "tiktok": ("TikTok", "snssdk1233://"),
    "facebook": ("Facebook", "fb://"),
    "twitter": ("X", "twitter://"), "x": ("X", "twitter://"),
    "uber": ("Uber", "uber://"),
    "waze": ("Waze", "waze://"),
    "gmail": ("Gmail", "googlegmail://"),
    "chatgpt": ("ChatGPT", "chatgpt://"),
    "mapas": ("Mapas", "maps://"), "maps": ("Mapas", "maps://"),
    "musica": ("Música", "music://"), "música": ("Música", "music://"),
    "apple music": ("Música", "music://"),
    "fotos": ("Fotos", "photos-redirect://"),
    "calendario": ("Calendário", "calshow://"), "calendário": ("Calendário", "calshow://"),
    "lembretes": ("Lembretes", "x-apple-reminderkit://"),
    "notas": ("Notas", "mobilenotes://"),
    "email": ("Mail", "message://"), "mail": ("Mail", "message://"),
    "atalhos": ("Atalhos", "shortcuts://"),
    "safari": ("Safari", "x-web-search://"),
    "app store": ("App Store", "itms-apps://"),
    "definições": ("Definições", "App-prefs:"), "definicoes": ("Definições", "App-prefs:"),
    "ajustes": ("Ajustes", "App-prefs:"),
}

_NO_TELEMOVEL = r"(?:\s+n[oa]\s+(?:meu\s+|minha\s+)?(?:iphone|celular|telem[óo]vel|telefone))"
# "liga PARA o Tiago" — e só com "para": "liga a TV" e "liga a luz" são ordens
# a aparelhos, não chamadas (o "a" de "liga a" é artigo, não preposição).
LIGAR = re.compile(
    r"^\s*(?:jarvis[,\s]+)?(?:(?:liga|ligue|faz\s+uma\s+chamada)\s+(?:para|pra|pro)"
    r"|(?:telefona|telefone)\s+(?:para|pra|pro|ao|à|a))\s+"
    r"(?P<quem>.+?)" + _NO_TELEMOVEL + r"?\s*[.!?]*\s*$", re.IGNORECASE)
ABRIR_APP = re.compile(
    r"^\s*(?:jarvis[,\s]+)?(?:abr[ae]|abrir|inici[ae])\s+(?:o\s+|a\s+)?(?P<app>[\w\s]+?)"
    + _NO_TELEMOVEL + r"\s*[.!?]*\s*$", re.IGNORECASE)
TOCAR = re.compile(
    r"^\s*(?:jarvis[,\s]+)?(?:toca|toque|p[õo]e|coloca)\s+(?:a\s+(?:m[úu]sica\s+)?)?"
    r"(?P<o_que>.+?)" + _NO_TELEMOVEL + r"\s*[.!?]*\s*$", re.IGNORECASE)
NAVEGAR = re.compile(
    r"^\s*(?:jarvis[,\s]+)?(?:leva-me|leva\s+me|me\s+leva|navega|como\s+(?:chego|vou))"
    r"\s+(?:at[ée]\s+)?(?:para\s+(?:[oa]\s+)?|pra\s+|[àa]o?\s+|[oa]\s+)?(?P<destino>.+?)\s*[.!?]*\s*$",
    re.IGNORECASE)


def _numero_tel(numero: str, codigo_pais: str = "351") -> str:
    """"912345678" é um número português: sem o 351, o iPhone ligava para
    um número que não existe."""
    from core.mensagens import numero_internacional

    digitos = numero_internacional(numero, codigo_pais) or re.sub(r"\D", "", numero or "")
    return "+" + digitos if digitos else ""


def detectar(texto: str, contatos=None, musica: str = "spotify",
             codigo_pais: str = "351") -> Optional[AcaoIphone]:
    """A ação para o iPhone, ou None se o pedido não é para o telemóvel.

    `contatos` é o core.mensagens.Contatos (pode faltar: sem contactos, "liga
    para o Tiago" explica porquê em vez de ligar a ninguém).
    """
    t = (texto or "").strip()
    if not t:
        return None

    m = LIGAR.match(t)
    if m:
        quem = m.group("quem").strip()
        numero = re.sub(r"[^\d+]", "", quem)
        if len(re.sub(r"\D", "", numero)) >= 9:
            return AcaoIphone(f"A ligar para {quem}.",
                              "tel:" + _numero_tel(numero, codigo_pais))
        # "liga para o Tiago 715": o final do número desempata dois Davis.
        final = re.search(r"\s(\d{3,4})$", quem)
        nome = quem[:final.start()].strip() if final else quem
        if contatos is None:
            return AcaoIphone(f"Os contactos estão no PC, que está desligado. "
                              f"Diz o número de {nome} e eu ligo.")
        achados: List = contatos.achar(nome)
        if final:
            achados = [c for c in achados if c.numero.endswith(final.group(1))]
        if not achados:
            return AcaoIphone(f"Não encontrei {nome} nos teus contactos.")
        if len(achados) > 1:
            fins = " e em ".join(c.numero[-3:] for c in achados[:3])
            return AcaoIphone(f"Tenho {len(achados)} com esse nome, acabados em {fins}. "
                              f"Diz, por exemplo: liga para {nome} {achados[0].numero[-3:]}.")
        c = achados[0]
        return AcaoIphone(f"A ligar para {c.nome}.", "tel:" + _numero_tel(c.numero, codigo_pais))

    m = ABRIR_APP.match(t)
    if m:
        app = m.group("app").strip().lower()
        if app in APPS:
            nome, esquema = APPS[app]
            return AcaoIphone(f"A abrir o {nome}.", esquema)
        return AcaoIphone(f"Não sei abrir {m.group('app').strip()} no iPhone; "
                          f"diz-me outra app.")

    m = TOCAR.match(t)
    if m:
        o_que = m.group("o_que").strip()
        if musica == "apple":
            url = "music://music.apple.com/search?term=" + quote(o_que)
        elif musica == "youtube":
            url = "https://music.youtube.com/search?q=" + quote(o_que)
        else:
            url = "spotify:search:" + quote(o_que)
        return AcaoIphone(f"A tocar {o_que}.", url)

    m = NAVEGAR.match(t)
    if m:
        destino = m.group("destino").strip()
        return AcaoIphone(f"A abrir o caminho para {destino}.",
                          "maps://?daddr=" + quote(destino))
    return None
