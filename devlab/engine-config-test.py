#!/usr/bin/env python3
"""Проверка неинтерактивных настроек движка (install-engine.py).

Покрывает то, что раньше ломалось в E2E-прогоне:
  * privileged-приложения из каталога (var_unprivileged=0);
  * порты addon-приложений (dokploy/komodo) и обработку неизвестного порта;
  * ответы на интерактивные вопросы (Tomcat/PostgreSQL/Silverbullet/OpenCloud/
    Paperless-GPT/Newt) и раннюю проверку обязательных параметров;
  * увеличенный диск Silverbullet из catalog/overrides.toml.

Запуск:
    python3 devlab/engine-config-test.py
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_engine():
    spec = importlib.util.spec_from_file_location(
        "selfhost_install_engine", ROOT / "devlab/firstboot/install-engine.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class Env:
    """Временно выставить/убрать переменные окружения."""

    def __init__(self, **values: str | None):
        self.values = values
        self.saved: dict[str, str | None] = {}

    def __enter__(self):
        for key, value in self.values.items():
            self.saved[key] = os.environ.get(key)
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        return self

    def __exit__(self, *exc):
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def main() -> int:
    engine = load_engine()
    catalog = json.loads((ROOT / "catalog/snapshot/catalog.json").read_text())
    apps = {app["id"]: app for app in catalog["apps"]}

    # Privileged из каталога доходит до upstream через var_unprivileged.
    for app_id in ("iventoy", "unifi-os-server", "sqlserver2022", "dokploy"):
        assert apps[app_id]["privileged"] is True, app_id
        res = engine.app_resources(catalog, app_id)
        assert res["privileged"] is True, app_id
        assert engine.unprivileged_value(res) == "0", app_id
    res = engine.app_resources(catalog, "jellyfin")
    assert res["privileged"] is False
    assert engine.unprivileged_value(res) == "1"
    assert engine.app_resources(catalog, "нет-такого")["privileged"] is False

    # Порты addon-приложений и отсутствие ложного падения без порта.
    assert engine.APP_PORTS["dokploy"] == 3000
    assert engine.APP_PORTS["komodo"] == 9120
    assert engine.APP_PORTS["silverbullet"] == 3000
    assert engine.APP_PORTS["apache-tomcat"] == 8080

    # Ответы на вопросы upstream-скриптов.
    with Env(var_apache_tomcat_version=None, var_postgresql_version=None,
             var_opencloud_opencloud_fqdn=None, var_paperless_gpt_url=None,
             var_paperless_gpt_api_token=None, var_silverbullet_runtime_api=None,
             var_newt_agent=None):
        tomcat = engine.app_extra_env("apache-tomcat")
        assert tomcat["var_apache_tomcat_version"] == "11"
        assert tomcat["var_apache_tomcat_jdk_version"] == "21"
        pg = engine.app_extra_env("postgresql")
        assert pg == {"var_postgresql_version": "17",
                      "var_postgresql_adminer": "no"}
        silver = engine.app_extra_env("silverbullet")
        assert silver == {"var_silverbullet_runtime_api": "no"}
        paperless = engine.app_extra_env("paperless-gpt")
        assert paperless == {"var_paperless_gpt_enter_url": "no",
                             "var_paperless_gpt_enter_token": "no"}
        oc = engine.app_extra_env("opencloud")
        assert oc["var_opencloud_opencloud_fqdn"] == "opencloud.home.arpa"
        assert oc["var_opencloud_collabora_fqdn"] == "collabora.home.arpa"
        assert oc["var_opencloud_wopi_fqdn"] == "wopi.home.arpa"
        assert engine.app_extra_env("newt") == {"var_newt_agent": "newt"}

    # Пользовательские переменные окружения не перетираются дефолтами.
    with Env(var_apache_tomcat_version="10.1", var_postgresql_version="16",
             var_paperless_gpt_url="http://192.168.1.50:8000",
             var_paperless_gpt_api_token="tok",
             var_opencloud_opencloud_fqdn="cloud.example.com"):
        tomcat = engine.app_extra_env("apache-tomcat")
        assert "var_apache_tomcat_version" not in tomcat
        assert tomcat["var_apache_tomcat_jdk_version"] == "21"
        pg = engine.app_extra_env("postgresql")
        assert "var_postgresql_version" not in pg
        assert pg["var_postgresql_adminer"] == "no"
        paperless = engine.app_extra_env("paperless-gpt")
        assert paperless == {"var_paperless_gpt_enter_url": "yes",
                             "var_paperless_gpt_enter_token": "yes"}
        oc = engine.app_extra_env("opencloud")
        assert "var_opencloud_opencloud_fqdn" not in oc
        assert oc["var_opencloud_wopi_fqdn"] == "wopi.home.arpa"

    # Для проблемных приложений случайные вопросы не получают "y".
    for app_id in ("apache-tomcat", "postgresql", "silverbullet",
                   "paperless-gpt", "opencloud", "newt", "forgejo-runner"):
        assert engine.app_stdin(app_id) == "\n\n\n\n", app_id
    assert engine.app_stdin("jellyfin") == "y\ny\ny\n"

    # Обязательные внешние параметры проверяются до создания CT/VM.
    with Env(var_forgejo_instance=None, var_forgejo_runner_uuid=None,
             var_forgejo_runner_token=None, NEWT_ID=None, NEWT_SECRET=None,
             PANGOLIN_ENDPOINT=None, var_newt_id=None, var_newt_secret=None,
             var_newt_endpoint=None, VM_NETBIRD_DOMAIN=None):
        msg = engine.app_precheck("forgejo-runner")
        assert msg and "var_forgejo_runner_token" in msg
        msg = engine.app_precheck("newt")
        assert msg and "var_newt_id" in msg and "var_newt_endpoint" in msg
        msg = engine.app_precheck("netbird-server")
        assert msg and "VM_NETBIRD_DOMAIN" in msg
        assert engine.app_precheck("jellyfin") is None
    with Env(var_forgejo_instance="https://git.example.com",
             var_forgejo_runner_uuid="uuid",
             var_forgejo_runner_token="token"):
        assert engine.app_precheck("forgejo-runner") is None

    # Ресурс Silverbullet из overrides.toml (2 GB upstream -> 4 GB).
    assert apps["silverbullet"]["resources"]["disk_gb"] == 4

    # IP контейнеров выдаёт DHCP сети: upstream-скрипты получают var_net=dhcp,
    # унаследованные статические var_gateway/var_ns не передаются.
    with Env(var_net="192.168.1.201/24", var_gateway="192.168.1.1",
             var_ns="192.168.1.1"):
        env = engine.helper_env()
        assert env["var_net"] == "dhcp"
        assert "var_gateway" not in env and "var_ns" not in env
    assert engine.parse_ipv4_output("192.168.1.77 10.0.0.5\n") == "192.168.1.77"
    assert engine.parse_ipv4_output("127.0.0.1 fe80::1\n") is None
    assert engine.parse_ipv4_output("") is None
    assert engine.parse_container_network(
        "10.77.0.100/24",
        "default via 10.77.0.1 dev eth0 proto dhcp src 10.77.0.100") == {
            "ip": "10.77.0.100", "prefix": 24, "gateway": "10.77.0.1"}
    assert engine.parse_container_network("", "") is None
    assert engine.static_net0_value(
        "name=eth0,bridge=vmbr0,ip=dhcp,type=veth",
        "10.77.0.100", 24, "10.77.0.1") == (
            "name=eth0,bridge=vmbr0,ip=10.77.0.100/24,type=veth,"
            "gw=10.77.0.1")
    assert engine.static_net0_value(
        "ip=192.168.1.5/24,gw=192.168.1.1,hwaddr=BC:24:11:00:00:01",
        "192.168.1.6", 24, "192.168.1.254") == (
            "ip=192.168.1.6/24,gw=192.168.1.254,"
            "hwaddr=BC:24:11:00:00:01")
    ifaces = engine.static_interfaces_text("10.77.0.100", 24, "10.77.0.1")
    assert "iface eth0 inet static" in ifaces
    assert "address 10.77.0.100/24" in ifaces
    assert "gateway 10.77.0.1" in ifaces
    # qemu-guest-agent: LAN-адрес должен выбираться, а не docker0/hassio.
    guest = engine.parse_vm_guest_ips([
        {"name": "lo", "ip-addresses": [
            {"ip-address": "127.0.0.1", "ip-address-type": "ipv4"}]},
        {"name": "docker0", "ip-addresses": [
            {"ip-address": "172.30.232.1", "ip-address-type": "ipv4"}]},
        {"name": "enp6s18", "ip-addresses": [
            {"ip-address": "192.168.1.124", "ip-address-type": "ipv4"},
            {"ip-address": "fe80::1", "ip-address-type": "ipv6"}]},
    ])
    assert guest == ["172.30.232.1", "192.168.1.124"], guest
    assert engine.parse_vm_guest_ips({"result": [
        {"name": "eth0", "ip-addresses": [
            {"ip-address": "192.168.1.55", "ip-address-type": "ipv4"}]}]}) \
        == ["192.168.1.55"]
    assert engine.parse_vm_guest_ips([]) == []
    assert engine.dhcp_failure("No IP assigned to CT 201 after 60 attempts")
    assert engine.dhcp_failure("No DHCP server answers on its bridge")
    assert not engine.dhcp_failure("curl: (35) TLS connect error")

    # Повтор установки CT при сетевых/TLS-обрывах скачивания.
    assert engine.transient_failure("curl: (35) TLS connect error: unexpected eof")
    assert engine.transient_failure("Git DNS:github.com:(  ✖ )")
    assert engine.transient_failure(
        "Failed to download GPG key for docker from: "
        "https://download.docker.com/linux/debian/gpg")
    assert engine.transient_failure(
        "APT: Package manager error (broken packages / dependency problems)"
        " E: Cannot initiate the connection to deb.debian.org:80")
    assert not engine.transient_failure("Error: App: Unsupported OS")

    # Делители блоков файла доступов: ширина фиксированная, заголовок по центру.
    for title in ("SMB", "ONLYOFFICE", "ПАРОЛИ.НЕ-ЗАБЫВАЕМ-СМЕНИТЬ"):
        divider = engine.credential_divider(title)
        assert len(divider) == engine.CREDENTIAL_DIVIDER_WIDTH, divider
        assert divider.startswith("-") and divider.endswith("-"), divider
        pos = divider.index(title)
        left, right = pos, len(divider) - pos - len(title)
        assert abs(left - right) <= 1, (left, right, divider)

    # OnlyOffice: порт 8083, URL, правка .env nextExplorer и файл доступов.
    assert engine.APP_PORTS["onlyoffice"] == 8083
    assert engine.onlyoffice_url({"ip": "192.168.1.213"}) == \
        "http://192.168.1.213:8083"
    assert engine.onlyoffice_url({"ip": "192.168.1.213",
                                  "url": "http://192.168.1.213"}) == \
        "http://192.168.1.213:8083"
    assert engine.onlyoffice_url({"url": "http://10.0.0.5:8083/"}) == \
        "http://10.0.0.5:8083"
    env_text = (
        "PUBLIC_URL=192.168.1.206:3000\n"
        "# ONLYOFFICE_URL=\n"
        "# ONLYOFFICE_SECRET=\n"
        "# ONLYOFFICE_LANG=\n"
        "# ONLYOFFICE_FORCE_SAVE=\n"
        "KEEP_ME=1\n"
    )
    oo_env = {
        "PUBLIC_URL": "http://192.168.1.206:3000",
        "ONLYOFFICE_URL": "http://192.168.1.213:8083",
        "ONLYOFFICE_SECRET": "a0ca03926d2af95d6745694bf8a4efc5",
        "ONLYOFFICE_LANG": "ru",
        "ONLYOFFICE_FORCE_SAVE": "true",
    }
    updated = engine.update_env_text(env_text, oo_env)
    assert "PUBLIC_URL=http://192.168.1.206:3000" in updated
    assert "ONLYOFFICE_URL=http://192.168.1.213:8083" in updated
    assert "# ONLYOFFICE_URL" not in updated
    assert "KEEP_ME=1" in updated
    assert engine.update_env_text(updated, oo_env) == updated

    with tempfile.TemporaryDirectory(prefix="onlyoffice-test-") as tmp:
        tmp_path = Path(tmp)
        saved = (engine.CREDENTIALS_HOST_DIR, engine.CREDENTIALS_PUBLIC_TXT,
                 engine.CONTAINERS_FILE, engine.CATALOG_FILE)
        try:
            engine.CREDENTIALS_HOST_DIR = tmp_path
            engine.CREDENTIALS_PUBLIC_TXT = tmp_path / "credentials.txt"
            engine.CONTAINERS_FILE = tmp_path / "containers.json"
            engine.CONTAINERS_FILE.write_text(json.dumps({
                "onlyoffice": {"ctid": 208, "ip": "192.168.1.213",
                               "url": "http://192.168.1.213:8083"},
                "nextexplorer": {"ctid": 205, "ip": "192.168.1.206",
                                 "url": "http://192.168.1.206:3000"},
            }))
            engine.CATALOG_FILE = tmp_path / "catalog.json"
            engine.CATALOG_FILE.write_text(json.dumps({"apps": [
                {"id": "onlyoffice", "name": "ONLYOFFICE"},
                {"id": "nextexplorer", "name": "nextExplorer"},
            ]}))
            engine.write_credentials({"onlyoffice": {
                "app": "onlyoffice", "name": "ONLYOFFICE",
                "url": "http://192.168.1.213:8083",
                "secret": "a0ca03926d2af95d6745694bf8a4efc5",
            }})
            cred_text = engine.CREDENTIALS_PUBLIC_TXT.read_text()
            assert ("ONLYOFFICE: URL http://192.168.1.213:8083 / "
                    "JWT-секрет a0ca03926d2af95d6745694bf8a4efc5") in cred_text
            for heading in ("ПАРОЛИ.НЕ-ЗАБЫВАЕМ-СМЕНИТЬ", "SMB", "ONLYOFFICE",
                            "РЕКОМЕНДУЕМЫЕ IP-АДРЕСА И ПОРТЫ"):
                assert any(line == engine.credential_divider(heading)
                           for line in cred_text.splitlines()), heading
            assert ("Рекомендуем закрепить на вашем сетевом оборудовании "
                    "следующие адреса и порты:") in cred_text
            assert "nextExplorer — 192.168.1.206:3000" in cred_text
            assert "ONLYOFFICE — 192.168.1.213:8083" in cred_text
            assert cred_text.index("nextExplorer — 192.168.1.206:3000") < \
                cred_text.index("ONLYOFFICE — 192.168.1.213:8083")
            assert cred_text.index("РЕКОМЕНДУЕМЫЕ IP-АДРЕСА И ПОРТЫ") < \
                cred_text.index("ПАРОЛИ.НЕ-ЗАБЫВАЕМ-СМЕНИТЬ")
            assert engine.service_port("samba", {"url": "http://x:5001"}) == 445
            assert engine.service_port("onlyoffice", {
                "url": "http://192.168.1.213:8083"}) == 8083
            assert engine.credential_ip_sort_key("192.168.1.99") < \
                engine.credential_ip_sort_key("192.168.1.201")
            assert "pct stop 208" in cred_text
            assert "pct exec 205 -- systemctl restart nextexplorer" in cred_text
            parsed = engine.read_credentials()
            assert parsed["onlyoffice"]["url"] == "http://192.168.1.213:8083"
            assert parsed["onlyoffice"]["secret"] == "a0ca03926d2af95d6745694bf8a4efc5"
        finally:
            (engine.CREDENTIALS_HOST_DIR, engine.CREDENTIALS_PUBLIC_TXT,
             engine.CONTAINERS_FILE, engine.CATALOG_FILE) = saved

    print("engine-config: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
