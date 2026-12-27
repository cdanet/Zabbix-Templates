# Consultoria de provedores

Painel web para cuidar dos clientes da consultoria (acessos, pagamentos, chamados e agenda) e
instalar os serviços básicos de cada provedor.

## Painel

- **Clientes:** cadastro, contrato e acessos (Mikrotik, servidor, OLT...). O botão *Instalar serviços*
  usa esses acessos, e as senhas do Zabbix e do Grafana voltam para o cadastro no fim.
- **Pagamentos:** a mensalidade é lançada sozinha todo mês; você marca o que recebeu. Aceita cobrança
  avulsa. É só controle: não emite boleto, Pix nem nota fiscal.
- **Chamados:** prioridade, situação, histórico e agendamento de atendimento.
- **Agenda:** compromissos e vencimentos da semana. O que ficou pendente continua aparecendo.

No primeiro acesso você cria a **senha mestra**. Ela cifra as senhas dos clientes e **não pode ser
recuperada**. Só as senhas são cifradas; os demais dados ficam legíveis no arquivo do banco.

**Backup:** com o programa fechado, copie a pasta `clientes/`. O banco é `clientes/painel.db`.

## Instalação dos serviços

Prepara a rede e os serviços básicos de um provedor de Internet:
você informa os acessos do Mikrotik e do servidor, confere o plano e aprova.

| Serviço | Programa | Endereço |
|---|---|---|
| DNS recursivo | Unbound | IP do servidor, porta 53 |
| Speedtest | LibreSpeed | `http://servidor` |
| Monitoramento | Zabbix 7.0 LTS | `http://servidor:8080` |
| Gráficos | Grafana | `http://servidor:3000` |

## Requisitos

- **Seu computador:** Python 3.10 ou mais novo, com acesso SSH aos dois equipamentos.
- **Servidor:** Debian ou Ubuntu recém-instalado, IP fixo, root ou sudo, acesso à internet.
  Sugestão: 4 vCPU, 8 GB de RAM e 60 GB de disco. No Proxmox, prefira VM a LXC.
- **Mikrotik:** RouterOS 6.49 ou 7, SSH ligado e usuário com permissão total.

## Como usar

```
cd Provisionador
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt     # Windows: .venv\Scripts\pip
.venv/bin/python app.py                       # Windows: .venv\Scripts\python
```

Abra http://127.0.0.1:5000, crie a senha mestra e cadastre o cliente com o Mikrotik e o servidor.
Na página dele, clique em **Instalar serviços** e depois em **Analisar** (só leitura).
Confira as VLANs, escolha a interface e clique em **Aplicar plano**.

## O que é definido sozinho

| VLAN | Uso | Rede |
|---|---|---|
| 10 | Gerência | /24 do bloco de infraestrutura |
| 20 | Servidores | /24 |
| 30 | OLTs, switches e rádios | /24 |
| 100 | Clientes PPPoE | pool em 100.64.0.0/10, calculado pelos assinantes + 25% |
| 200 | Corporativo | /24 |

O bloco padrão é o primeiro `10.x.0.0/21` livre. A análise desvia das VLANs, dos IPs e dos pools
que já existem no Mikrotik, e das redes do servidor. Rotas estáticas e dinâmicas **não** são
conferidas: se o cliente tem outras redes internas roteadas, informe o bloco manualmente.
Para mudar VLANs ou usos, edite `SERVICOS` em `provisionador/plano.py`.

## Segurança

- A tela só abre no próprio computador. Senhas digitadas na instalação
  ficam só na memória; as do cadastro ficam cifradas.
- O servidor é instalado primeiro; se falhar, o Mikrotik não é alterado.
- No Mikrotik, a ferramenta só adiciona itens. A exceção é o SNMP: se estava desligado, ela o liga
  e bloqueia a leitura da comunidade padrão `public`.
- Se um comando falhar, tudo que foi aplicado no Mikrotik é desfeito.
- `clientes/<nome>/<data>/` guarda a configuração anterior, o rollback e o relatório.
  Essa pasta tem dados do cliente e não vai para o Git.
- As senhas geradas ficam em `/opt/provedor/.env` no servidor (só root lê).
- Zabbix e Grafana usam HTTP sem criptografia: não os exponha à internet.

Para desfazer no Mikrotik, cole o conteúdo de `mikrotik-rollback.rsc` no terminal dele.

## O que ainda fica manual

- Mover o servidor para a VLAN 20 (ele continua no IP que você informou).
- Servidor PPPoE, NAT/CGNAT, firewall e BGP.
- Tabela de VLANs em bridges com `vlan-filtering`.
- Entregar o DNS novo aos clientes no perfil PPPoE.
- Aparecer na lista do speedtest.net: exige cadastro na Ookla; o LibreSpeed é independente.

## Testes

```
.venv/bin/pip install pytest
.venv/bin/python -m pytest
```

Os testes usam um Mikrotik simulado. Antes do primeiro cliente, valide em um RouterOS real
(por exemplo, um CHR no Proxmox).
