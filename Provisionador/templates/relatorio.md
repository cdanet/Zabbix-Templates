# Provisionamento: {{ t.dados.cliente }}

Data: {{ data }}
Mikrotik: {{ t.estado.identidade }} ({{ t.dados.mk.host }}, RouterOS {{ t.estado.versao }})
Servidor: {{ t.dados.srv.host }} ({{ t.sistema }})

## VLANs (interface {{ p.trunk }})

| VLAN | Uso | Rede | Gateway |
|---|---|---|---|
{% for v in p.vlans %}| {{ v.id }} | {{ v.descricao }} | {{ v.rede or p.cgnat }} | {{ v.gateway or "pool PPPoE" }} |
{% endfor %}
## Serviços

{% for a in t.acessos %}- {{ a.nome }}: {{ a.url }}
{% endfor %}
As senhas estão em `/opt/provedor/.env` no servidor.
{% if t.avisos_finais %}
## Pendências

{% for a in t.avisos_finais %}- {{ a }}
{% endfor %}{% endif %}
