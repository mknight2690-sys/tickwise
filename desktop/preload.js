'use strict';
const { contextBridge, ipcRenderer } = require('electron');
const inv = c => (...a) => ipcRenderer.invoke(c, ...a);
contextBridge.exposeInMainWorld('rk', {
  health: inv('rk:health'), history: inv('rk:history'), audit: inv('rk:audit'), send: inv('rk:send'), stop: inv('rk:stop'), clear: inv('rk:clear'), confirm: inv('rk:confirm'), setModel: inv('rk:setModel'),
  onEvent: cb => ipcRenderer.on('rk', (_e, ev) => cb(ev))
});
contextBridge.exposeInMainWorld('tw', {
  windows: inv('windows'), compare: inv('compare'), openMarket: inv('openMarket'), prefs: inv('prefs'), setPrefs: inv('setPrefs'), testNotify: inv('testNotify'),
  onEvent: cb => ipcRenderer.on('event', (_e, ev) => cb(ev)),
  status: inv('status'), log: inv('log'), wallet: inv('wallet'), busy: inv('busy'),
  start: inv('start'), stop: inv('stop'), restart: inv('restart'), task: inv('task'),
  setMode: inv('setMode'), setBankroll: inv('setBankroll'), setMaxPerWindow: inv('setMaxPerWindow'), setLogin: inv('setLogin'), openDir: inv('openDir'),
  vaultStatus: inv('vaultStatus'), vaultVerify: inv('vaultVerify'), vaultSave: inv('vaultSave'), vaultDetect: inv('vaultDetect'),
  vaultUsSave: inv('vaultUsSave'), vaultUsDetect: inv('vaultUsDetect'), vaultUsVerify: inv('vaultUsVerify'), setVenue: inv('setVenue')
});
