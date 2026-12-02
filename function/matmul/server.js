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
    parentPort.postMessage({result, kernel_start: (performance.timeOrigin+start)/1000, kernel_end: (performance.timeOrigin+performance.now())/1000, cpu_s: (cpu.user + cpu.system) / 1e6, kernel_s: (performance.now() - start) / 1000, worker: threadId});
  });
} else {
  const fs = require('node:fs');
  const eventFd = process.env.WORKER_EVENT_LOG ? fs.openSync(process.env.WORKER_EVENT_LOG, 'a') : 1;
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
    const id = req.headers['x-request-id'];
    const record = (event, fields = {}) => fs.writeSync(eventFd, JSON.stringify({event, id, t: Date.now()/1000, ...fields}) + '\n');
    let stage = 'read_request';
    res.once('finish', () => record('response_written', {http_status: res.statusCode}));
    res.once('close', () => {
      if (!res.writableFinished) record('error', {stage: 'response_write', detail: 'connection closed before finish'});
    });
    record('admitted', {active});
    try {
      const chunks = [];
      for await (const chunk of req) chunks.push(chunk);
      stage = 'decode';
      const payload = JSON.parse(Buffer.concat(chunks));
      stage = 'worker_start';
      worker = idle.pop();
      const reused = !!worker;
      if (!worker) worker = await spawn();
      const dispatch = (performance.now() - arrival) / 1000;
      record('dispatch', {created, reused, dispatch});
      stage = 'handler';
      const answer = await new Promise((resolve, reject) => {
        worker.once('error', reject);
        worker.once('message', message => {
          worker.removeListener('error', reject);
          resolve(message);
        });
        worker.postMessage(payload);
      });
      idle.push(worker);
      record('handler_completed');
      stage = 'response_write';
      res.setHeader('content-type', 'application/json');
      res.end(JSON.stringify({...answer, active: overlap, created, reused, dispatch_s: dispatch}));
    } catch (error) {
      record('error', {stage, exception_type: error.name, errno: error.errno, detail: String(error)});
      res.writeHead(500);
      res.end(JSON.stringify({error: String(error)}));
    } finally {
      active--;
    }
  }
  spawn().then(worker => {
    idle.push(worker);
    http.createServer(handle).listen(Number(process.env.PORT || 8080));
    http.createServer((req, res) => res.end('ready')).listen(Number(process.env.HEALTH_PORT || 8081));
  });
}
