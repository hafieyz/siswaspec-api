#!/usr/bin/env node
// Create the four admin secrets for the SiswaSpecs API. Run once, on your own
// computer:
//
//   node scripts/admin-setup.mjs
//
// It asks for a password twice (typing is hidden), then prints the Google
// Authenticator setup, 10 recovery codes and the four Railway variables.
// It writes nothing to disk and makes no network calls. Node standard library only.
import { randomBytes, scryptSync, createHash } from 'node:crypto';
import process from 'node:process';

const MIN_LENGTH = 12;
const ISSUER = 'SiswaSpecs';
// 32 letters and digits without the look-alikes 0, o, 1 and l.
const CODE_ALPHABET = 'abcdefghijkmnpqrstuvwxyz23456789';
const B32_ALPHABET = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567';

const HELP = `Usage: node scripts/admin-setup.mjs

Asks for the admin password twice (hidden, at least ${MIN_LENGTH} characters) and
prints the Google Authenticator setup, 10 recovery codes and the four Railway
variables. Writes nothing to disk.

  --json   For the automated test only: reads the password from the
           ADMIN_SETUP_PASSWORD environment variable and prints JSON.
           Do not use it to make your real secrets.
  --help   Show this text.`;

function fail(message) {
  process.stderr.write(`${message}\n`);
  process.exit(1);
}

function checkLength(password) {
  if ([...password].length < MIN_LENGTH) {
    fail(`The password must be at least ${MIN_LENGTH} characters.`);
  }
}

function base32(bytes) {
  let bits = 0;
  let value = 0;
  let out = '';
  for (const byte of bytes) {
    value = (value << 8) | byte;
    bits += 8;
    while (bits >= 5) {
      out += B32_ALPHABET[(value >>> (bits - 5)) & 31];
      bits -= 5;
    }
  }
  if (bits > 0) out += B32_ALPHABET[(value << (5 - bits)) & 31];
  return out;
}

function hashPassword(password) {
  const salt = randomBytes(16);
  const hash = scryptSync(password, salt, 32, { N: 16384, r: 8, p: 1 });
  return ['scrypt', '16384', '8', '1', salt.toString('base64'), hash.toString('base64')].join('$');
}

function recoveryCodes(count) {
  const codes = new Set();
  while (codes.size < count) {
    // 32 symbols, so byte & 31 picks each one with equal chance.
    const chars = [...randomBytes(8)].map((b) => CODE_ALPHABET[b & 31]).join('');
    codes.add(`${chars.slice(0, 4)}-${chars.slice(4)}`);
  }
  return [...codes];
}

function makeSecrets(password) {
  const secret = base32(randomBytes(20)); // 20 bytes -> 32 characters, no padding
  const recovery = recoveryCodes(10);
  const env = {
    ADMIN_PASSWORD_HASH: hashPassword(password),
    ADMIN_TOTP_SECRET: secret,
    ADMIN_RECOVERY_HASHES: recovery
      .map((c) => createHash('sha256').update(c, 'utf8').digest('hex'))
      .join(','),
    ADMIN_SESSION_KEY: randomBytes(32).toString('base64url'),
  };
  return { env, recovery, secret };
}

function readHidden(prompt) {
  return new Promise((resolve) => {
    const stdin = process.stdin;
    process.stderr.write(prompt);
    stdin.setRawMode(true);
    stdin.resume();
    stdin.setEncoding('utf8');
    let input = '';
    const done = () => {
      stdin.setRawMode(false);
      stdin.pause();
      stdin.removeListener('data', onData);
      process.stderr.write('\n');
    };
    const onData = (chunk) => {
      for (const ch of chunk) {
        if (ch === '\r' || ch === '\n') {
          done();
          resolve(input);
          return;
        }
        if (ch === '\u0003' || ch === '\u0004') {
          // Ctrl-C / Ctrl-D
          done();
          fail('Cancelled.');
        }
        if (ch === '\u007f' || ch === '\b') {
          input = [...input].slice(0, -1).join('');
        } else if (ch >= ' ') {
          input += ch;
        }
      }
    };
    stdin.on('data', onData);
  });
}

function printHuman({ env, recovery, secret }) {
  const uri = `otpauth://totp/${ISSUER}:admin?secret=${secret}&issuer=${ISSUER}`;
  const lines = [
    '',
    '!! The text below contains SECRETS. Paste the four variables into Railway',
    '!! Variables only. Keep the recovery codes offline (on paper or in a',
    '!! password manager). Never commit them, put them in chat, or share them.',
    '',
    '1. Google Authenticator: add an account with this link or setup key.',
    `   Link:      ${uri}`,
    `   Setup key: ${secret}`,
    '   Optional, to see a QR code to scan in this terminal:',
    `   npx qrcode-terminal '${uri}'`,
    '',
    '2. Recovery codes. Each works once, in place of an Authenticator code:',
    ...recovery.map((c) => `   ${c}`),
    '',
    '3. Railway variables for the siswaspec-api service:',
    ...Object.entries(env).map(([name, value]) => `${name}=${value}`),
    '',
  ];
  process.stdout.write(lines.join('\n') + '\n');
}

async function main() {
  const args = process.argv.slice(2);
  if (args.includes('--help') || args.includes('-h')) {
    process.stdout.write(HELP + '\n');
    return;
  }
  const unknown = args.filter((a) => a !== '--json');
  if (unknown.length) fail(`Unknown option: ${unknown[0]}\n\n${HELP}`);

  if (args.includes('--json')) {
    const password = process.env.ADMIN_SETUP_PASSWORD;
    if (!password) fail('--json needs ADMIN_SETUP_PASSWORD (for the automated test only).');
    checkLength(password);
    process.stdout.write(JSON.stringify(makeSecrets(password)) + '\n');
    return;
  }

  if (!process.stdin.isTTY) fail('Run this in a terminal so the password can be typed hidden.');
  const first = await readHidden(`Admin password (at least ${MIN_LENGTH} characters): `);
  checkLength(first);
  const second = await readHidden('Type it again: ');
  if (first !== second) fail('The two passwords do not match. Nothing was created.');
  printHuman(makeSecrets(first));
}

main();
