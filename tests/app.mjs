// node --test tests/app.mjs mit dem gebauten Server in ../../vink/app.
import assert from 'node:assert/strict';
import { execFileSync, spawn, spawnSync } from 'node:child_process';
import { once } from 'node:events';
import { appendFileSync, chmodSync, copyFileSync, existsSync, cpSync, mkdirSync, mkdtempSync, readFileSync, rmSync, statSync, symlinkSync, writeFileSync } from 'node:fs';
import { createServer, request } from 'node:http';
import { userInfo } from 'node:os';
import { resolve } from 'node:path';
import test from 'node:test';
import { setTimeout as sleep } from 'node:timers/promises';

const root = resolve(import.meta.dirname, '..');
const source = process.env.APP_DIR || resolve(root, '../vink/app');
const database = root + '/vink/rootfs/usr/local/bin/database';

function vorbereiten(dir) {
    // Ohne Root laufen alle Schritte mit der eigenen Gruppe. Vor PostgreSQL anhalten.
    const run = readFileSync(root + '/vink/rootfs/etc/s6-overlay/s6-rc.d/postgres/run', 'utf8')
        .replace(/\/data\b/g, dir + '/data').replaceAll('/run/postgresql', dir + '/socket')
        .replace(/^[ \t]*chown .*$/gm, '').replace(/^chgrp \S+/gm, 'chgrp ' + process.getgid())
        .split('exec su-exec')[0];
    execFileSync('sh', ['-eu'], { input: run });
}

test('Dienste dürfen den Datenordner durchqueren, private Dateien bleiben geschützt', t => {
    const dir = mkdtempSync('/tmp/vink-start-');
    t.after(() => rmSync(dir, { recursive: true, force: true }));
    mkdirSync(dir + '/data', { mode: 0o700 });
    writeFileSync(dir + '/data/options.json', '{}', { mode: 0o644 });
    writeFileSync(dir + '/data/privat', '', { mode: 0o600 });
    vorbereiten(dir);
    const mode = path => statSync(dir + '/data' + path).mode & 0o777;
    assert.equal(mode(''), 0o710);
    for (const path of ['/options.json', '/privat']) assert.equal(mode(path), 0o600);
    for (const path of ['/database', '/push']) assert.equal(mode(path), 0o700);
});

test('Nach dem HAOS-Import sind Datenbankdateien und Schlüssel wieder privat', t => {
    const dir = mkdtempSync('/tmp/vink-restore-');
    t.after(() => rmSync(dir, { recursive: true, force: true }));
    const data = dir + '/data';
    mkdirSync(data + '/database/pg/base', { recursive: true });
    mkdirSync(data + '/push');
    const paths = ['/database/pg/base/123', '/database/backup.dump', '/push/vapid.json'];
    writeFileSync(data + '/options.json', '{}');
    for (const path of paths) writeFileSync(data + path, 'Test', { mode: 0o644 });
    vorbereiten(dir);
    for (const path of paths) {
        assert.equal(statSync(data + path).mode & 0o777, 0o600, path);
        assert.equal(readFileSync(data + path, 'utf8'), 'Test');
    }
    assert.equal(statSync(data + '/database/pg/base').mode & 0o777, 0o700);
});

test('Ein unzugänglicher Datenordner gilt nicht als Sicherung im Stillstand', { skip: process.getuid() === 0 }, t => {
    const dir = mkdtempSync('/tmp/vink-restore-');
    mkdirSync(dir + '/pg', { mode: 0o600 });
    t.after(() => {
        chmodSync(dir + '/pg', 0o700);
        rmSync(dir, { recursive: true, force: true });
    });
    const result = spawnSync(database, ['start'], {
        env: { PATH: process.env.PATH, PGHOST: dir, DATA_DIR: dir }, timeout: 5000
    });
    assert.equal(existsSync(dir + '/cold'), false);
    assert.equal(result.status, 1);
    assert.match(String(result.stderr), /Zugriffsrechte/);
});

test('Webdienst nennt den internen Hostnamen und Port des Supervisors', t => {
    const dir = mkdtempSync('/tmp/vink-web-');
    t.after(() => rmSync(dir, { recursive: true, force: true }));
    const run = readFileSync(root + '/vink/rootfs/etc/s6-overlay/s6-rc.d/web/run', 'utf8')
        .replace('cd /app', 'cd ' + dir).replace('/data/options.json', '/dev/null');
    writeFileSync(dir + '/hostname', '#!/bin/sh\necho local-vink\n', { mode: 0o700 });
    writeFileSync(dir + '/su-exec', '#!/bin/sh\nshift\nexec "$@"\n', { mode: 0o700 });
    writeFileSync(dir + '/node', '#!/bin/sh\necho "$EIGENE_ADRESSE"\n', { mode: 0o700 });
    const output = execFileSync('sh', ['-eu'], {
        input: run.replace('/usr/local/bin/database prepare', 'true'), env: { PATH: dir + ':/usr/bin:/bin' }
    });
    assert.equal(output.toString().trim(), 'http://local-vink:3000');
});

test('Feste Adresse lässt interne API-Aufrufe zu und leitet Browser weiter', { timeout: 10000 }, async t => {
    const dir = mkdtempSync('/tmp/vink-proxy-');
    let web;
    t.after(async () => {
        await stop(web, 'SIGKILL');
        rmSync(dir, { recursive: true, force: true });
    });
    symlinkSync(source + '/node_modules', dir + '/node_modules');
    copyFileSync(root + '/vink/server.mjs', dir + '/server.mjs');
    mkdirSync(dir + '/src/lib/server/db', { recursive: true });
    writeFileSync(dir + '/src/lib/server/db/migrate.ts', '');
    mkdirSync(dir + '/build');
    writeFileSync(dir + '/build/handler.js', `
        export function handler(req, res) {
            if (req.url === '/einrichten') return res.writeHead(303, { location: '/anmelden' }).end();
            res.writeHead(200).end();
        }
    `);
    const host = 'local-vink:3000';
    const socket = createServer().listen(0, '127.0.0.1');
    await once(socket, 'listening');
    const port = socket.address().port;
    socket.close();
    web = spawn(process.execPath, ['server.mjs'], {
        cwd: dir, env: { HOST: '127.0.0.1', PORT: String(port), PUSH_DIR: dir, EIGENE_ADRESSE: 'http://' + host }
    });
    web.stdin.end(JSON.stringify({ origin: 'https://vink.example.org' }));
    await Promise.race([once(web.stdout, 'data'), once(web, 'exit').then(() => assert.fail('Start fehlgeschlagen'))]);
    const status = (path, headers = { host }) => new Promise((resolve, reject) => {
        request({ hostname: '127.0.0.1', port, path, headers }, res => {
            res.resume();
            resolve(res.statusCode);
        }).on('error', reject).end();
    });
    assert.equal(await status('/api/v1/anklopfen?von=test'), 200);
    assert.equal(await status('/api/v1/info', { host: 'fremd:3000' }), 302);
    assert.equal(await status('/api/v1/info', { host, cookie: 'probe=1' }), 302);
    assert.equal(await status('/api/v1/info', { host, origin: 'https://example.org' }), 302);
    assert.equal(await status('/api/v1/../anmelden'), 302);
    assert.equal(await status('/anmelden'), 302);
});

async function stop(child, signal) {
    if (!child || child.exitCode !== null || child.signalCode) return;
    const finished = once(child, 'exit');
    child.kill(signal);
    await finished;
}

test('Home Assistant mit PostgreSQL 18', { timeout: 90000 }, async t => {
    const dir = mkdtempSync('/tmp/vink-ha-');
    const env = { PATH: process.env.PATH, PGHOST: dir, DATA_DIR: dir + '/database' };
    const db = action => execFileSync(database, [action], { env, timeout: 30000, stdio: 'pipe' });
    const sql = query => execFileSync('psql', ['-XAt', '-d', 'vink', '-c', query], { env }).toString().trim();
    const secret = 'Nur-im-Test-' + crypto.randomUUID();
    const log = [];
    let pg, web;
    t.after(async () => {
        await stop(web, 'SIGTERM');
        await stop(pg, 'SIGINT');
        rmSync(dir, { recursive: true, force: true });
        assert.ok(!log.join('').includes(secret), 'Zugangsdaten im Protokoll');
    });

    mkdirSync(env.DATA_DIR);
    const pgdata = env.DATA_DIR + '/pg';
    function startDatabase() {
        pg = spawn(database, ['start'], { env, stdio: 'inherit' });
        db('prepare');
    }
    startDatabase();
    // Der Test läuft als ein einzelner lokaler Benutzer statt als zwei Containerkonten.
    writeFileSync(pgdata + '/pg_hba.conf', 'local vink vink peer map=app\n' + readFileSync(pgdata + '/pg_hba.conf'));
    appendFileSync(pgdata + '/pg_ident.conf', 'app ' + userInfo().username + ' vink\n');
    sql('SELECT pg_reload_conf()');
    for (const path of ['build', 'node_modules', 'src', 'drizzle', 'package.json']) symlinkSync(source + '/' + path, dir + '/' + path);
    copyFileSync(root + '/vink/server.mjs', dir + '/server.mjs');
    const socket = createServer().listen(0, '127.0.0.1');
    await once(socket, 'listening');
    const port = socket.address().port;
    socket.close();
    const origin = 'http://127.0.0.1:' + port;
    const config = {
        cwd: dir,
        env: {
            PATH: process.env.PATH, HOST: '127.0.0.1', PORT: String(port), PUSH_DIR: dir,
            DATABASE_URL: 'postgres://vink@localhost/vink?host=' + dir, NODE_ENV: 'production'
        }
    };
    const options = { username: 'Änne', password: secret };

    const get = path => fetch(origin + path, { redirect: 'manual' });
    async function start(options) {
        web = spawn(process.execPath, ['server.mjs'], config);
        web.stdin.end(JSON.stringify(options));
        for (const stream of [web.stdout, web.stderr]) stream.on('data', data => log.push(String(data)));
        for (let i = 0; i < 200 && web.exitCode === null; i++) {
            await sleep(50);
            if ((await get('/gesundheit').catch(() => null))?.ok) return;
        }
        assert.fail('Weboberfläche nicht erreichbar. ' + log.join('').replaceAll(secret, '…'));
    }

    await t.test('Unvollständige Einrichtung öffnet keinen Zugang und protokolliert kein Geheimnis', () => {
        const result = spawnSync(process.execPath, ['server.mjs'], {
            ...config, timeout: 15000, input: JSON.stringify({ password: secret })
        });
        assert.equal(result.status, 1);
        assert.match(String(result.stderr), /Konfiguration/);
        assert.ok(!String(result.stderr + result.stdout).includes(secret));
    });

    await start(options);
    const keys = readFileSync(dir + '/vapid.json');
    await t.test('Anmelden über den Heimnetz-Port mit dem vorgesehenen Konto', async () => {
        const closed = await get('/einrichten');
        assert.equal(closed.headers.get('location'), '/anmelden');
        const result = await fetch(origin + '/anmelden', {
            method: 'POST', redirect: 'manual', headers: { origin, accept: 'text/html', 'x-app-scheme': 'https' },
            body: new URLSearchParams({ benutzername: 'Änne', passwort: secret })
        });
        assert.equal(result.status, 303);
        assert.match(result.headers.get('set-cookie'), /vink_sitzung=/);
        assert.doesNotMatch(result.headers.get('set-cookie'), /Secure/i);
        assert.equal(sql('SELECT count(*) FROM sitzung'), '1');
    });
    await stop(web, 'SIGTERM');

    await t.test('Neustart behält das Konto und leitet den App-Knopf zur HTTPS-Adresse um', async () => {
        await start({ origin: 'https://vink.example.org/' });
        assert.equal((await get('/')).headers.get('location'), 'https://vink.example.org/');
        assert.equal(sql('SELECT count(*) FROM benutzer'), '1');
        assert.deepEqual(readFileSync(dir + '/vapid.json'), keys);
    });

    await t.test('Hinter dem HTTPS-Proxy bleibt das Cookie auf HTTPS beschränkt', async () => {
        const response = await new Promise((resolve, reject) => {
            const req = request(origin + '/anmelden', {
                method: 'POST',
                headers: {
                    host: 'vink.example.org', origin: 'https://vink.example.org', accept: 'text/html',
                    'x-forwarded-proto': 'https', 'x-forwarded-for': '127.0.0.1',
                    'content-type': 'application/x-www-form-urlencoded'
                }
            }, resolve);
            req.on('error', reject);
            req.end(new URLSearchParams({ benutzername: 'Änne', passwort: secret }).toString());
        });
        response.resume();
        assert.equal(response.statusCode, 303);
        assert.match(response.headers['set-cookie'][0], /Secure/i);
    });
    await stop(web, 'SIGTERM');

    db('pre');
    const backup = dir + '/backup';
    cpSync(env.DATA_DIR, backup, { recursive: true, filter: path => path !== env.DATA_DIR + '/local' });
    sql("UPDATE benutzer SET anzeigename='Neuer'");
    await stop(pg, 'SIGINT');
    await t.test('Abgebrochene Sicherung setzt spätere Änderungen nicht zurück', () => {
        startDatabase();
        assert.equal(sql('SELECT anzeigename FROM benutzer'), 'Neuer');
        db('post');
    });
    await stop(pg, 'SIGINT');

    await t.test('Sicherung bei gestoppter App kommt ohne Dump aus', () => {
        rmSync(env.DATA_DIR + '/local');
        startDatabase();
        assert.equal(sql('SELECT anzeigename FROM benutzer'), 'Neuer');
        assert.equal(sql('SELECT count(*) FROM sitzung'), '0');
    });
    const pid = readFileSync(pgdata + '/postmaster.pid');
    await stop(pg, 'SIGINT');

    await t.test('Nach einem Abbruch darf eine alte PID die Sicherung im Stillstand nicht blockieren', () => {
        rmSync(env.DATA_DIR + '/local');
        writeFileSync(pgdata + '/postmaster.pid', pid);
        startDatabase();
        assert.equal(sql('SELECT anzeigename FROM benutzer'), 'Neuer');
    });
    await stop(pg, 'SIGINT');

    env.DATA_DIR = backup;
    const dump = readFileSync(backup + '/backup.dump');
    await t.test('Eine Sicherung im Betrieb ohne Dump darf keine unvollständigen Daten laden', () => {
        rmSync(backup + '/backup.dump');
        const result = spawnSync(database, ['start'], { env, timeout: 5000 });
        assert.equal(result.status, 1);
        assert.match(String(result.stderr), /Sicherung der laufenden Datenbank fehlt/);
        writeFileSync(backup + '/backup.dump', dump);
    });
    await t.test('Beschädigter Dump stoppt die Einrichtung und lässt einen neuen Versuch zu', () => {
        writeFileSync(backup + '/backup.dump', 'unvollständig');
        assert.throws(startDatabase, /Sicherung/);
        writeFileSync(backup + '/backup.dump', dump);
    });
    await stop(pg, 'SIGINT');

    await t.test('Wiederherstellung nutzt den Dump und meldet alte Sitzungen ab', () => {
        startDatabase();
        assert.equal(sql('SELECT anzeigename FROM benutzer'), 'Änne');
        assert.equal(sql('SELECT count(*) FROM sitzung'), '0');
    });
});
