// node --test tests/app.mjs mit dem gebauten Server in ../../vink/app.
import assert from 'node:assert/strict';
import { execFileSync, spawn, spawnSync } from 'node:child_process';
import { once } from 'node:events';
import { appendFileSync, copyFileSync, cpSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { createServer, request } from 'node:http';
import { userInfo } from 'node:os';
import { resolve } from 'node:path';
import test from 'node:test';
import { setTimeout as sleep } from 'node:timers/promises';

const root = resolve(import.meta.dirname, '..');
const source = process.env.APP_DIR || resolve(root, '../vink/app');
const database = root + '/vink/rootfs/usr/local/bin/database';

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
    await stop(pg, 'SIGINT');

    env.DATA_DIR = backup;
    const dump = readFileSync(backup + '/backup.dump');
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
