import test from 'node:test';
import assert from 'node:assert/strict';
import {spawnSync} from 'node:child_process';
function run(command,files={}){const p=spawnSync(process.execPath,['execution-worker/worker.mjs'],{input:JSON.stringify({command,files}),encoding:'utf8',timeout:18000,env:{PATH:process.env.PATH}});assert.equal(p.status,0,p.stderr);return JSON.parse(p.stdout);}
test('real virtual pipe and redirect, no guessed output',()=>{const r=run('printf "b\\na\\nb\\n" | sort | uniq > result; cat result');assert.equal(r.stdout,'a\nb\n');assert.equal(Buffer.from(r.files.result,'base64').toString(),'a\nb\n');});
test('dynamic and external commands fall back before partial writes',()=>{for(const cmd of ['echo bad > x; python a.py','node x.js','x=python; $x x.py','bash test.sh']){const r=run(cmd);assert.equal(r.needs_sandbox,true);assert.equal(r.files,undefined);}});
test('virtual writes do not alter host and environment is empty',()=>{const r=run('echo isolated > marker; echo "$GITHUB_TOKEN"');assert.equal(r.stdout,'\n');});
test('loop work is bounded',()=>{const r=run('while true; do echo hi; done');assert.notEqual(r.exit_code,0);});

test('empty directories survive command boundaries',()=>{const a=run('mkdir folder');const b=run('cd folder; echo yes > result',a.files);assert.equal(Buffer.from(b.files['folder/result'],'base64').toString(),'yes\n');});
