#!/usr/bin/env node
/* Настройка Uptime Kuma через её socket.io API (версия 2.x).
 * Payload: JSON в stdin {url, username, password, monitors:[...]}.
 * Идемпотентно: уже существующие проверки (по URL или host:port) не дублируются.
 */
const { readFileSync } = require("fs");
const { io } = require("/opt/uptime-kuma/node_modules/socket.io-client");

const cfg = JSON.parse(readFileSync(0, "utf8"));
const url = cfg.url || "http://127.0.0.1:3001";

function call(socket, event, ...args) {
    return new Promise((resolve, reject) => {
        const timer = setTimeout(() => reject(new Error(`${event}: таймаут`)), 20000);
        socket.emit(event, ...args, (res) => {
            clearTimeout(timer);
            resolve(res);
        });
    });
}

function keyOf(monitor) {
    if (monitor.type === "http" || monitor.type === "keyword") {
        return `http:${monitor.url || ""}`;
    }
    return `net:${monitor.hostname || ""}:${monitor.port || ""}`;
}

(async () => {
    const socket = io(url, {
        transports: ["polling"],
        reconnection: false,
        timeout: 15000,
    });
    await new Promise((resolve, reject) => {
        socket.once("connect", resolve);
        socket.once("connect_error", reject);
    });

    try {
        const needSetup = await call(socket, "needSetup");
        if (needSetup === true) {
            const res = await call(socket, "setup", cfg.username, cfg.password);
            if (!res.ok) throw new Error(`setup: ${res.msg}`);
        }
        const login = await call(socket, "login", {
            username: cfg.username,
            password: cfg.password,
            token: "",
        });
        if (!login.ok) throw new Error(`login: ${login.msg}`);

        const monitorsPromise = new Promise((resolve) => {
            const timer = setTimeout(() => resolve([]), 5000);
            socket.once("monitorList", (list) => {
                clearTimeout(timer);
                resolve(Object.values(list || {}));
            });
        });
        await call(socket, "getMonitorList");
        const monitors = await monitorsPromise;

        const existing = new Set(monitors.map(keyOf));
        const added = [];
        for (const monitor of cfg.monitors) {
            const key = keyOf(monitor);
            if (existing.has(key)) continue;
            const res = await call(socket, "add", monitor);
            if (!res.ok) throw new Error(`add ${monitor.name}: ${res.msg}`);
            existing.add(key);
            added.push(monitor.name);
        }
        process.stdout.write(JSON.stringify({ ok: true, added, total: cfg.monitors.length }));
    } finally {
        socket.close();
    }
})().catch((err) => {
    process.stderr.write(String(err.message || err) + "\n");
    process.exit(1);
});
