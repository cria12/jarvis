#!/usr/bin/env bash
# Instalador do JARVIS para Linux e macOS.
#
#   ./instalar.sh            instala (pergunta antes de usar sudo/brew)
#   ./instalar.sh --sim      responde "sim" a tudo (instalação sem perguntas)
#   ./instalar.sh --sem-modelo   não descarrega o modelo do Ollama
#   ./instalar.sh --sem-ollama   nem instala o Ollama (CI, ou se ele está noutra máquina)
#
# O que faz, por ordem: verifica o Python (3.10–3.13), instala as bibliotecas
# do sistema que faltam (PortAudio, Tesseract), cria o .venv, instala as
# dependências (com CUDA se houver placa NVIDIA), cria o config.yaml a partir
# do exemplo, instala/arranca o Ollama, descarrega o modelo e corre o
# diagnóstico (python jarvis.py doutor).
#
# Nunca pede nem guarda chaves: as integrações opcionais (WhatsApp, VPS…) ficam
# para o passo a passo em CONFIGURAR_COM_CLAUDE.md, e os segredos vão para
# data/ ou para o .env, que o git ignora.
set -euo pipefail
cd "$(dirname "$0")"

SIM=0; MODELO=1; OLLAMA=1
for a in "$@"; do
  case "$a" in
    --sim|-y) SIM=1 ;;
    --sem-modelo) MODELO=0 ;;
    --sem-ollama) OLLAMA=0; MODELO=0 ;;
    -h|--help) sed -n '2,16p' "$0"; exit 0 ;;
  esac
done

verde() { printf '\033[32m✔ %s\033[0m\n' "$*"; }
aviso() { printf '\033[33m⚠ %s\033[0m\n' "$*"; }
erro()  { printf '\033[31m✘ %s\033[0m\n' "$*" >&2; }
passo() { printf '\n\033[1m▶ %s\033[0m\n' "$*"; }
pergunta() {   # pergunta "texto" -> 0 se sim
  [ "$SIM" = 1 ] && return 0
  read -r -p "$1 [s/N] " r || true
  [[ "$r" =~ ^[sSyY] ]]
}

SO="$(uname -s)"
case "$SO" in
  Linux)  SISTEMA=linux ;;
  Darwin) SISTEMA=macos ;;
  *) erro "Sistema $SO não suportado por este script (no Windows use instalar.ps1)."; exit 1 ;;
esac
echo "JARVIS — instalação para $SISTEMA ($(uname -m))"

# ---------------------------------------------------------------- Python
passo "Python"
PY=""
for c in python3.12 python3.13 python3.11 python3.10 python3; do
  if command -v "$c" >/dev/null 2>&1; then
    v=$("$c" -c 'import sys; print("%d.%d" % sys.version_info[:2])')
    case "$v" in 3.10|3.11|3.12|3.13) PY="$c"; break ;; esac
  fi
done
if [ -z "$PY" ]; then
  erro "Precisa do Python 3.10 a 3.13."
  [ "$SISTEMA" = macos ] && echo "   brew install python@3.12"
  [ "$SISTEMA" = linux ] && echo "   sudo apt install python3 python3-venv   (ou dnf/pacman)"
  exit 1
fi
verde "$PY ($("$PY" --version 2>&1))"

# ---------------------------------------------------------------- sistema
passo "Bibliotecas do sistema (áudio e OCR)"
if [ "$SISTEMA" = macos ]; then
  if ! command -v brew >/dev/null 2>&1; then
    aviso "Sem o Homebrew (https://brew.sh): instale-o e corra este script outra vez,"
    aviso "ou instale à mão: portaudio, tesseract, tesseract-lang e o Ollama."
  else
    falta=()
    brew list portaudio >/dev/null 2>&1 || falta+=(portaudio)
    brew list tesseract >/dev/null 2>&1 || falta+=(tesseract tesseract-lang)
    if [ ${#falta[@]} -gt 0 ]; then
      if pergunta "Instalar com o brew: ${falta[*]}?"; then brew install "${falta[@]}"; fi
    fi
    verde "PortAudio e Tesseract"
  fi
else
  falta=""
  "$PY" -c "import ctypes.util,sys; sys.exit(0 if ctypes.util.find_library('portaudio') else 1)" || falta="portaudio"
  command -v tesseract >/dev/null 2>&1 || falta="$falta tesseract"
  "$PY" -c "import venv" 2>/dev/null || falta="$falta venv"
  if [ -n "$falta" ]; then
    if command -v apt-get >/dev/null 2>&1; then
      pk="libportaudio2 portaudio19-dev tesseract-ocr tesseract-ocr-por python3-venv python3-tk xclip"
      gestor="sudo apt-get install -y $pk"
    elif command -v dnf >/dev/null 2>&1; then
      pk="portaudio portaudio-devel tesseract tesseract-langpack-por python3-tkinter xclip"
      gestor="sudo dnf install -y $pk"
    elif command -v pacman >/dev/null 2>&1; then
      pk="portaudio tesseract tesseract-data-por tk xclip"
      gestor="sudo pacman -S --needed --noconfirm $pk"
    else
      gestor=""
    fi
    if [ -n "$gestor" ] && pergunta "Faltam:$falta. Correr: $gestor ?"; then
      $gestor
    else
      aviso "Faltam:$falta. Instale-os com o gestor de pacotes da sua distribuição."
    fi
  fi
  verde "PortAudio e Tesseract verificados"
fi

# ---------------------------------------------------------------- .venv
passo "Ambiente Python (.venv) e dependências"
[ -x .venv/bin/python ] || "$PY" -m venv .venv
.venv/bin/python -m pip install --upgrade pip wheel >/dev/null
.venv/bin/python -m pip install -r requirements.txt
if [ "$SISTEMA" = linux ] && command -v nvidia-smi >/dev/null 2>&1; then
  verde "Placa NVIDIA encontrada: a instalar o CUDA para o Whisper na GPU"
  .venv/bin/python -m pip install -r requirements-gpu.txt
fi
verde "Dependências instaladas"

# ---------------------------------------------------------------- config
passo "Configuração"
if [ ! -f config.yaml ]; then
  cp config.exemplo.yaml config.yaml
  verde "config.yaml criado a partir do exemplo (é seu: o git ignora-o)"
else
  verde "config.yaml já existe (não mexi)"
fi
[ -f .env ] || { cp .env.exemplo .env; chmod 600 .env; verde ".env criado (só leitura sua)"; }
mkdir -p data/documents

# ---------------------------------------------------------------- Ollama
passo "Ollama (o modelo de linguagem local)"
if [ "$OLLAMA" = 0 ]; then
  aviso "Ollama saltado (--sem-ollama)"
elif ! command -v ollama >/dev/null 2>&1; then
  if [ "$SISTEMA" = macos ]; then
    if command -v brew >/dev/null 2>&1 && pergunta "Instalar o Ollama com o brew?"; then
      brew install ollama
    else
      aviso "Instale o Ollama de https://ollama.com/download e corra este script outra vez."
    fi
  else
    if pergunta "Instalar o Ollama (script oficial de ollama.com, usa sudo)?"; then
      curl -fsSL https://ollama.com/install.sh -o /tmp/ollama-install.sh
      sh /tmp/ollama-install.sh
    else
      aviso "Instale o Ollama de https://ollama.com/download e corra este script outra vez."
    fi
  fi
fi
if [ "$OLLAMA" = 1 ] && command -v ollama >/dev/null 2>&1; then
  if ! curl -fsS --max-time 2 http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
    (nohup ollama serve >/dev/null 2>&1 &) ; sleep 3
  fi
  MOD=$(.venv/bin/python -c "import yaml;print(yaml.safe_load(open('config.yaml'))['llm']['model'])")
  if [ "$MODELO" = 1 ]; then
    if ollama list 2>/dev/null | awk '{print $1}' | grep -qx "$MOD"; then
      verde "Modelo $MOD já descarregado"
    elif pergunta "Descarregar o modelo $MOD (alguns GB)?"; then
      ollama pull "$MOD"
    fi
  fi
fi

# ---------------------------------------------------------------- arranque
chmod +x iniciar.sh 2>/dev/null || true
if [ "$SISTEMA" = linux ] && [ -d "$HOME/.config" ] && pergunta "Arrancar o JARVIS sozinho ao entrar na sessão?"; then
  mkdir -p "$HOME/.config/autostart"
  cat > "$HOME/.config/autostart/jarvis.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=JARVIS
Exec=$(pwd)/iniciar.sh
X-GNOME-Autostart-enabled=true
EOF
  verde "Arranque automático: ~/.config/autostart/jarvis.desktop"
fi

# ---------------------------------------------------------------- diagnóstico
passo "Diagnóstico"
.venv/bin/python jarvis.py doutor || aviso "O diagnóstico encontrou algo: veja acima (o mais comum é o Ollama ainda não ter o modelo)."

cat <<EOF

✔ Instalado.
   Arrancar:          ./iniciar.sh            (painel em http://127.0.0.1:8765)
   Os seus documentos: data/documents/  e depois  .venv/bin/python jarvis.py indexar
   Configurar o resto (WhatsApp, telemóvel, voz): CONFIGURAR_COM_CLAUDE.md
EOF
