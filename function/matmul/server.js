'use strict';
const http = require('node:http');
const {performance} = require('node:perf_hooks');
const {Worker, isMainThread, parentPort, threadId} = require('node:worker_threads');

if (!isMainThread) {
  const {multiply} = require('./kernel');
  multiply({size: 3, seed: 42, products: 1});
  parentPort.postMessage({ready: true});
  parentPort.on('message', payload => {
    const start = performance.now();
    const before = process.cpuUsage();
    const result = multiply(payload);
    const cpu = process.cpuUsage(before);
    parentPort.postMessage({result, cpu_s: (cpu.user + cpu.system) / 1e6, kernel_s: (performance.now() - start) / 1000, worker: threadId});
  });
} else {
  const idle = [];
  let active = 0;
  let created = 0;
  async function spawn() {
    created++;
    const worker = new Worker(__filename);
    await new Promise((resolve, reject) => {
      worker.once('message', resolve);
      worker.once('error', reject);
    });
    return worker;
  }
  async function handle(req, res) {
    const arrival = performance.now();
    active++;
    const overlap = active;
    let worker;
    try {
      const chunks = [];
      for await (const chunk of req) chunks.push(chunk);
      const payload = JSON.parse(Buffer.concat(chunks));
      worker = idle.pop();
      const reused = !!worker;
      if (!worker) worker = await spawn();
      const dispatch = (performance.now() - arrival) / 1000;
      const answer = await new Promise((resolve, reject) => {
        worker.once('error', reject);
        worker.once('message', message => {
          worker.removeListener('error', reject);
          resolve(message);
        });
        worker.postMessage(payload);
      });
      idle.push(worker);
      res.setHeader('content-type', 'application/json');
      res.end(JSON.stringify({...answer, active: overlap, created, reused, dispatch_s: dispatch}));
    } catch (error) {
      res.writeHead(500);
      res.end(JSON.stringify({error: String(error)}));
    } finally {
      active--;
    }
  }
  spawn().then(worker => {
    idle.push(worker);
    http.createServer(handle).listen(8080);
    http.createServer((req, res) => res.end('ready')).listen(8081);
  });
}
