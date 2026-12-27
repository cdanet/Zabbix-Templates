#!/usr/bin/env bash
# Enviado e executado como root pelo Provisionador. Pode rodar de novo sem perder dados.
set -euo pipefail
origem=$(cd "$(dirname "$0")" && pwd)
destino=/opt/provedor
export DEBIAN_FRONTEND=noninteractive
. /etc/os-release

command -v curl >/dev/null && command -v openssl >/dev/null || {
  apt-get update -qq; apt-get install -y -qq curl openssl ca-certificates; }

if ! command -v docker >/dev/null; then
  echo "Instalando Docker (repositorio oficial)"
  apt-get update -qq && apt-get install -y -qq ca-certificates
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL "https://download.docker.com/linux/$ID/gpg" -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/$ID $VERSION_CODENAME stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get update -qq
  apt-get install -y -qq docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi
docker compose version >/dev/null 2>&1 || {
  echo "Ha um Docker instalado sem o plugin 'docker compose' v2. Instale o plugin e rode de novo."; exit 1; }

install -d -m 755 "$destino" "$destino/unbound" "$destino/speedtest"
install -m 644 "$origem/docker-compose.yml" "$destino/"
install -m 644 "$origem/Dockerfile" "$origem/unbound.conf" "$destino/unbound/"
install -m 755 "$origem/sem-ipv6.sh" "$destino/speedtest/"

# As senhas so sao geradas uma vez: o banco guarda a primeira.
if [ ! -s "$destino/.env" ]; then
  umask 077
  for v in POSTGRES_PASSWORD ZABBIX_ADMIN_PASSWORD ZABBIX_GRAFANA_PASSWORD GRAFANA_ADMIN_PASSWORD SPEEDTEST_PASSWORD; do
    echo "$v=$(openssl rand -hex 12)"
  done > "$destino/.env.novo"
  mv "$destino/.env.novo" "$destino/.env"
fi

cd "$destino"
echo "Baixando imagens"
docker compose pull -q --ignore-buildable
echo "Montando o DNS"
docker compose build -q dns
docker run --rm --entrypoint unbound-checkconf -v "$destino/unbound/unbound.conf:/c.conf:ro" provedor-unbound /c.conf
echo "Iniciando servicos"
docker compose up -d --quiet-pull
docker compose restart dns

echo "Aguardando o Zabbix criar o banco"
for _ in $(seq 120); do
  if curl -fsS --noproxy '*' --max-time 5 -H 'Content-Type: application/json' \
      -d '{"jsonrpc":"2.0","method":"apiinfo.version","params":{},"id":1}' \
      http://127.0.0.1:8080/api_jsonrpc.php 2>/dev/null | grep -q '"result"'; then
    echo "Servicos no ar"; exit 0
  fi
  sleep 3
done
echo "O Zabbix nao respondeu em 6 minutos. Veja: docker compose -f $destino/docker-compose.yml logs"
exit 1
