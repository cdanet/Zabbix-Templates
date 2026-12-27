#!/bin/bash
# O nginx da imagem nao sobe em servidores com IPv6 desligado no kernel.
sed -i '/listen \[::\]/d' /config/nginx/site-confs/*.conf
