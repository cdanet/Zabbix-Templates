FROM ubuntu:24.04
RUN apt-get update \
 && apt-get install -y --no-install-recommends unbound dns-root-data bind9-dnsutils \
 && rm -rf /var/lib/apt/lists/* \
 && install -o unbound -g unbound -m 644 /usr/share/dns/root.key /var/lib/unbound/root.key
CMD ["unbound", "-d", "-c", "/etc/unbound/provedor.conf"]
