// Add localhost access to the two new Services without rebuilding an existing Kind node.
import {execFileSync as exec} from 'node:child_process';
import {mkdirSync,writeFileSync} from 'node:fs';
import {homedir} from 'node:os';
const home=homedir(),dir=home+'/.config/mini-agent/forwards';mkdirSync(dir,{recursive:true});
const agentDir=home+'/Library/LaunchAgents';mkdirSync(agentDir,{recursive:true});
const kubectl=exec('which',['kubectl'],{encoding:'utf8'}).trim();
const xml=s=>s.replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;');
for(const [lane,port] of [['deepseekharness',8785],['cursor',8786]]){
 const label='local.mini-agent.'+lane+'-forward',file=agentDir+'/'+label+'.plist';
 const args=[kubectl,'--kubeconfig='+home+'/.kube/config','--context=kind-mini-agent','-n','mini-agent','port-forward','service/'+lane,port+':8765','--address=127.0.0.1'];
 const body=`<?xml version="1.0" encoding="UTF-8"?><!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd"><plist version="1.0"><dict><key>Label</key><string>${label}</string><key>ProgramArguments</key><array>${args.map(x=>'<string>'+xml(x)+'</string>').join('')}</array><key>RunAtLoad</key><true/><key>KeepAlive</key><true/><key>ThrottleInterval</key><integer>10</integer><key>StandardOutPath</key><string>${xml(dir+'/'+lane+'.log')}</string><key>StandardErrorPath</key><string>${xml(dir+'/'+lane+'-error.log')}</string></dict></plist>`;
 writeFileSync(file,body);try{exec('launchctl',['bootout','gui/'+process.getuid()+'/'+label],{stdio:'ignore'});}catch{}
 exec('launchctl',['bootstrap','gui/'+process.getuid(),file]);console.log(lane+': http://127.0.0.1:'+port);
}
