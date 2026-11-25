# Original regression fixture. Run only in an owned test container.
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import base64

FILES = {
    "/case": "<html><script>\nglobalThis.results={};addEventListener('message',e=>{if(e.data.kind)results[e.data.kind]=e.data.value});\n(async()=>{const m=await WebAssembly.instantiateStreaming(fetch('/module.wasm'),{env:{bump:n=>n+7}});globalThis.instance=m.instance;results.wasm=instance.exports.run(9);\nglobalThis.worker=new Worker('/worker.js');worker.onmessage=e=>{results[e.data.kind]=e.data.value??e.data.length};const buffer=new ArrayBuffer(4);new Uint8Array(buffer)[0]=42;worker.postMessage({kind:'transfer',buffer},[buffer]);results.detached=buffer.byteLength;\nglobalThis.shared=new SharedWorker('/shared.js');shared.port.start();shared.port.onmessage=e=>results.shared=e.data.value;shared.port.postMessage(3);\nconst reg=await navigator.serviceWorker.register('/sw.js');await navigator.serviceWorker.ready;results.serviceReady=true;\n})();\n</script><iframe src='/frame'></iframe><iframe src='http://127.0.0.1:9000/frame?cross'></iframe></html>",
    "/frame": "<script>fetch('/seen?frame='+location.search);parent.postMessage({kind:location.search?'cross':'same',value:13},'*');</script>",
    "/worker.js": "globalThis.workerResult=null;\n(async()=>{const m=await WebAssembly.instantiateStreaming(fetch('/module.wasm'),{env:{bump:n=>n+7}});globalThis.instance=m.instance;workerResult=instance.exports.run(5);postMessage({kind:'worker',value:workerResult});const child=new Worker('/nested.js');globalThis.child=child;child.onmessage=e=>postMessage(e.data);})();\nonmessage=e=>{if(e.data.kind==='transfer'){postMessage({kind:'transfer',length:e.data.buffer.byteLength,value:new Uint8Array(e.data.buffer)[0]});}};\n",
    "/nested.js": "postMessage({kind:'nested',value:11});onmessage=e=>postMessage(e.data);",
    "/shared.js": "onconnect=e=>{const port=e.ports[0];port.onmessage=e=>port.postMessage({value:e.data+17});port.start();};",
    "/sw.js": "addEventListener('install',e=>e.waitUntil(skipWaiting()));addEventListener('activate',e=>e.waitUntil(clients.claim()));addEventListener('message',e=>{globalThis.lastValue=e.data;fetch('/seen?sw='+e.data);e.source.postMessage({kind:'service',value:e.data+19});});",
}
MODULE = base64.b64decode(
    "AGFzbQEAAAABCwJgAX8Bf2ABfgF+AgwBA2VudgRidW1wAAADBQQAAAEABQQBAQEDBysFA3J1bgABBGdyb3cAAgppZGVudGl0eTY0AAMEdHJhcAAEBm1lbW9yeQIACh8EDQBBACAANgIAIAAQAAsGACAAQAALBAAgAAsDAAAL"
)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        route = self.path.split("?")[0]
        body = (
            MODULE
            if route == "/module.wasm"
            else FILES.get(route, "<html>fixture ready</html>").encode()
        )
        self.send_response(200)
        self.send_header(
            "Content-Type",
            "application/wasm"
            if route == "/module.wasm"
            else "application/javascript"
            if route.endswith(".js")
            else "text/html",
        )
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


ThreadingHTTPServer(("0.0.0.0", 9000), Handler).serve_forever()
