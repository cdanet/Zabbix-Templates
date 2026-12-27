"""Pos-instalacao: configura Zabbix e Grafana pelas APIs."""
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
TEMPLATES = [
    "RR Mikrotik SNMP Info Geral",
    "RR Mikrotik SNMP CPU Discovery",
    "RR Mikrotik SNMP Interf. Comentadas Trafego",
]
ZBX = "http://127.0.0.1:8080/api_jsonrpc.php"
GRAF = "http://127.0.0.1:3000"
PLUGIN = "alexanderzobnin-zabbix-app"


class ErroAPI(RuntimeError):
    pass


class Zabbix:
    def __init__(self, srv):
        self.srv, self.token = srv, None

    def __call__(self, metodo, **params):
        return self.chamar(metodo, params)

    def chamar(self, metodo, params):
        corpo = {"jsonrpc": "2.0", "method": metodo, "params": params, "id": 1}
        if self.token:
            corpo["auth"] = self.token
        codigo, r = self.srv.http("POST", ZBX, corpo)
        if codigo != 200 or not isinstance(r, dict):
            raise ErroAPI(f"Zabbix respondeu HTTP {codigo} em {metodo}")
        if "error" in r:
            raise ErroAPI(f"Zabbix {metodo}: {r['error'].get('data')}")
        return r["result"]

    def entrar(self, senha):
        try:
            self.token = self("user.login", username="Admin", password=senha)
        except ErroAPI:
            # primeira execucao: troca a senha de fabrica
            self.token = self("user.login", username="Admin", password="zabbix")
            self("user.update", userid="1", current_passwd="zabbix", passwd=senha)
            self.token = None
            self.token = self("user.login", username="Admin", password=senha)


def _grupo(z, nome):
    g = z("hostgroup.get", filter={"name": [nome]})
    return g[0]["groupid"] if g else z("hostgroup.create", name=nome)["groupids"][0]


def configurar_zabbix(srv, senhas, mikrotik_ip, identidade, comunidade, log):
    z = Zabbix(srv)
    z.entrar(senhas["ZABBIX_ADMIN_PASSWORD"])
    log("Zabbix: senha padrão trocada")

    regra = {"createMissing": True, "updateExisting": False}
    cria = {"createMissing": True}
    for nome in TEMPLATES:
        z("configuration.import", format="xml",
          source=(REPO / "Mikrotik" / f"{nome}.xml").read_text(encoding="utf-8"),
          rules={"template_groups": regra, "host_groups": regra, "templates": regra,
                 "items": regra, "discoveryRules": regra, "triggers": regra, "graphs": regra,
                 "valueMaps": regra, "templateLinkage": cria, "templateDashboards": regra})
    log(f"Zabbix: {len(TEMPLATES)} templates Mikrotik do repositório importados")
    tids = [{"templateid": t["templateid"]} for t in
            z("template.get", filter={"host": TEMPLATES}, output=["templateid"])]

    grupo = _grupo(z, "Provedor")
    iface = {"type": 2, "main": 1, "useip": 1, "ip": mikrotik_ip, "dns": "", "port": "161",
             "details": {"version": 2, "bulk": 1, "community": "{$SNMP_COMMUNITY}"}}
    macros = [{"macro": "{$SNMP_COMMUNITY}", "value": comunidade, "type": 1}]
    host = z("host.get", filter={"host": ["mikrotik-borda"]}, output=["hostid"])
    if host:
        hid = host[0]["hostid"]
        z("host.update", hostid=hid, macros=macros)
    else:
        hid = z("host.create", host="mikrotik-borda", name=f"Mikrotik {identidade}"[:128],
                groups=[{"groupid": grupo}], interfaces=[iface], macros=macros,
                templates=tids)["hostids"][0]
    log("Zabbix: Mikrotik cadastrado")

    # o host padrao aponta para 127.0.0.1, mas o agente roda em outro container
    padrao = z("host.get", filter={"host": ["Zabbix server"]}, output=["hostid"],
               selectInterfaces=["interfaceid"])
    if padrao and padrao[0]["interfaces"]:
        z("hostinterface.update", interfaceid=padrao[0]["interfaces"][0]["interfaceid"],
          useip=0, dns="zabbix-agent")
        z("host.update", hostid=padrao[0]["hostid"], status=0)

    # Grafana usa um usuario proprio, so com leitura
    ug = z("usergroup.get", filter={"name": ["Grafana leitura"]})
    if not ug:
        grupos = [{"id": g["groupid"], "permission": 2} for g in
                  z("hostgroup.get", output=["groupid"])]
        ugid = z("usergroup.create", name="Grafana leitura",
                 hostgroup_rights=grupos)["usrgrpids"][0]
    else:
        ugid = ug[0]["usrgrpid"]
    if not z("user.get", filter={"username": ["grafana"]}):
        z("user.create", username="grafana", passwd=senhas["ZABBIX_GRAFANA_PASSWORD"],
          roleid="1", usrgrps=[{"usrgrpid": ugid}])
    log("Zabbix: usuário de leitura do Grafana pronto")
    return z, hid


def snmp_respondeu(z, hostid, espera=120):
    fim = time.time() + espera
    while time.time() < fim:
        i = z("hostinterface.get", hostids=hostid, output=["available"])
        if i and i[0]["available"] == "1":
            return True
        time.sleep(5)
    return False


def configurar_grafana(srv, senhas, log, espera=180):
    """Levanta ErroAPI se o plugin do Zabbix nao puder ser usado."""
    adm = ("admin", senhas["GRAFANA_ADMIN_PASSWORD"])
    fim = time.time() + espera
    while True:
        codigo, _ = srv.http("GET", f"{GRAF}/api/plugins/{PLUGIN}/settings", basico=adm)
        if codigo == 200:
            break
        if codigo == 401:
            raise ErroAPI("Grafana recusou a senha de administrador.")
        if time.time() > fim:
            raise ErroAPI("O plugin do Zabbix não foi baixado pelo Grafana "
                          "(o servidor acessa grafana.com?).")
        time.sleep(5)
    srv.http("POST", f"{GRAF}/api/plugins/{PLUGIN}/settings", {"enabled": True}, adm)
    if srv.http("GET", f"{GRAF}/api/datasources/name/Zabbix", basico=adm)[0] != 200:
        codigo, r = srv.http("POST", f"{GRAF}/api/datasources", {
            "name": "Zabbix", "type": "alexanderzobnin-zabbix-datasource", "access": "proxy",
            "isDefault": True, "url": "http://zabbix-web:8080/api_jsonrpc.php",
            "jsonData": {"username": "grafana", "trends": True},
            "secureJsonData": {"password": senhas["ZABBIX_GRAFANA_PASSWORD"]}}, adm)
        if codigo != 200:
            raise ErroAPI(f"Grafana não aceitou a fonte de dados (HTTP {codigo}).")
    log("Grafana: fonte de dados Zabbix pronta")
