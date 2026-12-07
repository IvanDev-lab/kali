#!/usr/bin/env bash
# Lanza el simulador como programa de escritorio (sin navegador ni servidor).
set -e
cd "$(dirname "$0")"
exec python3 PranxHacker.py "$@"
