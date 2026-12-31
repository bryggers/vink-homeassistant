import { createServer } from 'node:http';
import { once } from 'node:events';
import { existsSync, readFileSync, renameSync, writeFileSync } from 'node:fs';
import { generateVAPIDKeys } from 'web-push';

function stop(message) {
    console.error('Vink:', message);
    process.exit(1);
}

function address(value) {
    let url;
    try {
        url = new URL(value);
    } catch {
        return null;
    }
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password ||
        url.port === '0' || url.search || url.hash || /\s/.test(value)) return null;
    return url;
}

function configure(options) {
    if (options.origin) {
        const url = address(options.origin);
        if (!url || url.pathname !== '/') {
            stop('Gib unter „Feste Adresse“ nur die Adresse mit http:// oder https:// und bei Bedarf den Port an.');
        }
        process.env.ORIGIN = url.origin;
        if (url.protocol === 'https:') process.env.ADDRESS_HEADER = 'x-forwarded-for';
    } else {
        // Ohne feste Adresse darf der Browser den Port wählen, aber kein
        // fremder Header das Protokoll. Der Adapter nimmt sonst HTTPS an.
        process.env.PROTOCOL_HEADER = 'x-app-scheme';
    }
}

function pushKeys() {
    const file = (process.env.PUSH_DIR || '/data/push') + '/vapid.json';
    if (!existsSync(file)) {
        writeFileSync(file + '.new', JSON.stringify(generateVAPIDKeys()), { mode: 0o600 });
        renameSync(file + '.new', file);
    }
    const { publicKey, privateKey } = JSON.parse(readFileSync(file, 'utf8'));
    if (!publicKey || !privateKey) stop('Die Schlüssel für Mitteilungen fehlen. Stelle die letzte Sicherung wieder her.');
    process.env.VAPID_PUBLIC_KEY = publicKey;
    process.env.VAPID_PRIVATE_KEY = privateKey;
    process.env.VAPID_SUBJECT = 'https://github.com/bryggers/vink';
}

// Vink prüft und speichert das Konto selbst. Erst wenn /einrichten
// geschlossen ist, darf der Server im Heimnetz Anfragen annehmen.
async function firstAccount(handle, options) {
    const local = createServer(handle).listen(0, '127.0.0.1');
    await once(local, 'listening');
    try {
        const base = 'http://127.0.0.1:' + local.address().port;
        const origin = process.env.ORIGIN || base;
        const request = (path, init) => fetch(base + path, {
            redirect: 'manual', signal: AbortSignal.timeout(30000), ...init
        });
        const closed = response => response.status === 303 && response.headers.get('location') === '/anmelden';
        const check = await request('/einrichten');
        if (closed(check)) return;
        if (check.status !== 200) stop('Das erste Konto ließ sich nicht prüfen. Starte die App erneut.');
        const name = options.username?.trim();
        if (!name || !options.password) {
            stop('Trag in der Konfiguration Benutzername und Passwort für das erste Konto ein und starte die App erneut.');
        }
        const created = await request('/einrichten', {
            method: 'POST', headers: { origin, accept: 'text/html' },
            body: new URLSearchParams({ benutzername: name, anzeigename: name, passwort: options.password })
        });
        if (created.status !== 303 || !closed(await request('/einrichten'))) {
            stop('Prüfe den Benutzernamen (2 bis 40 Zeichen ohne Leerzeichen) und das Passwort (10 bis 1024 Zeichen).');
        }
        const cookie = created.headers.get('set-cookie')?.split(';')[0];
        if (cookie) await request('/abmelden', { method: 'POST', headers: { origin, cookie }, body: new URLSearchParams() });
        console.log('Leere nach der ersten Anmeldung das Passwortfeld in der App-Konfiguration von Home Assistant.');
    } finally {
        local.close();
    }
}

async function start() {
    const options = JSON.parse(readFileSync(0, 'utf8'));
    configure(options);
    pushKeys();
    await import('./src/lib/server/db/migrate.ts');
    const { handler } = await import('./build/handler.js');
    function handle(req, res) {
        req.headers['x-app-scheme'] = 'http';
        return handler(req, res, () => res.writeHead(404).end());
    }
    await firstAccount(handle, options);
    const origin = process.env.ORIGIN && new URL(process.env.ORIGIN);
    const internal = process.env.EIGENE_ADRESSE && new URL(process.env.EIGENE_ADRESSE);
    const server = createServer((req, res) => {
        // Die Apps sprechen intern direkt mit der API, auch bei fester Browser-Adresse.
        if (internal && req.headers.host === internal.host && !req.headers.cookie && !req.headers.origin &&
            /^\/api\/v1\/[a-zA-Z0-9_/-]+(?:\?|$)/.test(req.url)) return handle(req, res);
        // „Weboberfläche öffnen“ zeigt auf den lokalen Port, auch mit HTTPS.
        if (origin && req.url !== '/gesundheit' &&
            (req.headers.host !== origin.host ||
             (origin.protocol === 'https:' && req.headers['x-forwarded-proto'] !== 'https'))) {
            if (req.method === 'GET' || req.method === 'HEAD') {
                res.writeHead(302, { location: origin.href, 'cache-control': 'no-store' }).end();
            } else {
                res.writeHead(403).end('Bitte die in Home Assistant eingetragene Adresse verwenden.');
            }
            return;
        }
        return handle(req, res);
    });
    server.listen(Number(process.env.PORT || 3000), process.env.HOST || '0.0.0.0');
    await once(server, 'listening');
    console.log('Vink ist bereit.');
    for (const signal of ['SIGINT', 'SIGTERM']) {
        process.once(signal, () => {
            server.close(() => process.emit('sveltekit:shutdown', signal));
            setTimeout(() => server.closeAllConnections(), 10000).unref();
        });
    }
}

// Parse- und Laufzeitfehler können Eingaben, URL oder Schlüssel enthalten.
start().catch(() => stop('Start fehlgeschlagen. Prüfe Konfiguration, Datenbank und freien Speicher im Protokoll der App.'));
