const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("ace", {
  getConfig: () => ipcRenderer.invoke("ace:config"),
});
