#!/usr/bin/env node
// Inkwell server admin: accounts, bans, invites and the bots.
//
//   /opt/inkwell/admin.sh users [search]        list accounts (newest first)
//   /opt/inkwell/admin.sh ban <username>         refuse sign-in for an account
//   /opt/inkwell/admin.sh unban <username>
//   /opt/inkwell/admin.sh invite-only on|off     require an invite code to sign up
//   /opt/inkwell/admin.sh invite [uses] [note]   create an invite code (default 1 use)
//   /opt/inkwell/admin.sh invites                list invite codes
//   /opt/inkwell/admin.sh revoke <code>          stop an invite code working
//   /opt/inkwell/admin.sh bots on|off|status     CPU players that fill short lobbies
//
// A ban sets the account's access level to -1; the account server then refuses
// its sign-in and token requests. A player already in a match stays until their
// game next signs in.
//
// Bots: `on` creates /data/bots/enabled, `off` removes it; the bot service (bots/bot/daemon.py)
// looks at it every few seconds. Off stops new bots; bots in a match stay until it ends.
import { createRequire } from "node:module";
import crypto from "node:crypto";
import fs from "node:fs";

const require = createRequire("/opt/inkwell/account/package.json");
const mongoose = require("mongoose");

const url = process.env.PN_ACT_CONFIG_MONGO_CONNECTION_STRING;
if (!url) fail("PN_ACT_CONFIG_MONGO_CONNECTION_STRING is not set (run through admin.sh)");

const [cmd, ...args] = process.argv.slice(2);
if (cmd === "bots") {
  bots(args[0]);
  process.exit(0);
}
await mongoose.connect(url);
const db = mongoose.connection.db;
const pnids = db.collection("pnids");
const settings = db.collection("inkwell_settings");
const invites = db.collection("inkwell_invites");

try {
  switch (cmd) {
    case "users": {
      const q = args[0] ? { usernameLower: { $regex: escape(args[0].toLowerCase()) } } : {};
      const list = await pnids.find(q, { projection: { username: 1, pid: 1, access_level: 1, creation_date: 1, deleted: 1 } })
        .sort({ pid: -1 }).limit(200).toArray();
      for (const u of list) {
        const flags = [u.access_level < 0 && "BANNED", u.deleted && "deleted"].filter(Boolean).join(" ");
        console.log(`${String(u.pid).padEnd(11)} ${u.username.padEnd(17)} ${u.creation_date ?? ""} ${flags}`);
      }
      console.log(`${list.length} account(s)`);
      break;
    }
    case "ban":
    case "unban": {
      const name = need(args[0], "username");
      const level = cmd === "ban" ? -1 : 0;
      const r = await pnids.updateOne({ usernameLower: name.toLowerCase() }, { $set: { access_level: level } });
      if (!r.matchedCount) fail(`no account named ${name}`);
      console.log(`${name}: ${cmd === "ban" ? "banned" : "unbanned"}`);
      break;
    }
    case "invite-only": {
      const on = { on: true, off: false }[need(args[0], "on or off")];
      if (on === undefined) fail("say on or off");
      await settings.updateOne({ _id: "signup" }, { $set: { invite_only: on } }, { upsert: true });
      console.log(`invite-only sign-up is ${on ? "on" : "off"}`);
      break;
    }
    case "invite": {
      const uses = args[0] ? Number(args[0]) : 1;
      if (!Number.isInteger(uses) || uses < 1) fail("uses must be a whole number, 1 or more");
      const code = Array.from(crypto.randomBytes(8), (b) => "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"[b % 32]).join("");
      const pretty = `${code.slice(0, 4)}-${code.slice(4)}`;
      await invites.insertOne({ code: pretty, uses_left: uses, note: args.slice(1).join(" "), created: new Date(), used_by: [] });
      console.log(pretty);
      break;
    }
    case "invites": {
      const s = await settings.findOne({ _id: "signup" });
      console.log(`invite-only: ${s?.invite_only ? "on" : "off"}`);
      for (const i of await invites.find().sort({ created: -1 }).toArray()) {
        const used = (i.used_by ?? []).map((u) => u.username).join(", ");
        console.log(`${i.code}  ${String(i.uses_left).padStart(3)} left  ${i.note ?? ""}${used ? `  used by: ${used}` : ""}`);
      }
      break;
    }
    case "revoke": {
      const r = await invites.updateOne({ code: need(args[0], "code").toUpperCase() }, { $set: { uses_left: 0 } });
      if (!r.matchedCount) fail(`no invite ${args[0]}`);
      console.log(`${args[0]}: revoked`);
      break;
    }
    default:
      console.log("commands: users [search] | ban <user> | unban <user> | invite-only on|off | invite [uses] [note] | invites | revoke <code> | bots on|off|status");
      process.exitCode = cmd ? 1 : 0;
  }
} finally {
  await mongoose.disconnect();
}

function bots(what) {
  const dir = process.env.INKWELL_BOT_DIR || "/data/bots";
  const flag = `${dir}/enabled`;
  const forced = (process.env.INKWELL_BOTS ?? "").trim();
  if (what === "on" || what === "off") {
    fs.mkdirSync(dir, { recursive: true });
    if (what === "on") fs.writeFileSync(flag, `${new Date().toISOString()}\n`);
    else fs.rmSync(flag, { force: true });
    console.log(`bots are switched ${what}`);
    if (forced) console.log(`note: INKWELL_BOTS=${forced} is set on the container and decides instead of this switch`);
    return;
  }
  if (what && what !== "status") fail("say on, off or status");
  let s;
  try {
    s = JSON.parse(fs.readFileSync(process.env.INKWELL_BOT_STATUS || "/run/inkwell-bots.json", "utf8"));
  } catch {
    console.log(`switch: ${fs.existsSync(flag) ? "on" : "off"}; the bot service has not written its status (is it running? supervisorctl status bots)`);
    return;
  }
  const age = Math.round(Date.now() / 1000 - s.time);
  console.log(`switch: ${s.enabled ? "on" : "off"}${forced ? ` (INKWELL_BOTS=${forced})` : ""}`);
  console.log(`state: ${s.state}${age > 30 ? `  (status is ${age} s old: service not running?)` : ""}`);
  console.log(`fills sessions to ${s.fill_to} players after ${s.fill_delay} s; at most ${s.max_bots} bots; ${s.accounts} bot accounts`);
  console.log(`stage data: ${s.stages.length ? `${s.stages.length} stages` : "none"}`);
  const ports = Object.entries(s.ports).map(([a, b]) => `${a}->${b}`).join(" ");
  console.log(`udp ports at ${s.public_ip || "?"}: ${ports || "none"}`);
  console.log(`${s.bots.length} bot(s) playing`);
  for (const b of s.bots) {
    console.log(`  session ${b.session}  ${b.name.padEnd(10)} ${b.account.padEnd(13)} port ${b.port}  ${b.state}${b.stage ? `  ${b.stage}` : ""}  ${b.seconds} s`);
  }
  console.log(`${s.sessions.length} session(s) on the server`);
  for (const x of s.sessions) {
    const kind = x.regular ? "regular" : "other";
    console.log(`  session ${x.id}  host ${x.host}  ${x.players} player(s) + ${x.bots} bot(s)  ${kind}${x.open ? "" : ", closed"}${x.note ? `  (${x.note})` : ""}`);
  }
}
function need(v, what) {
  if (!v) fail(`missing ${what}`);
  return v;
}
function escape(s) {
  return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}
function fail(msg) {
  console.error(msg);
  process.exit(1);
}
