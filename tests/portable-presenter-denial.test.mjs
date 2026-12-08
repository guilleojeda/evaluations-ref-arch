import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { test } from 'node:test';

import {
  appFetch,
  awsEnvironment,
  call,
  fixture,
  getAction,
  httpEvent,
  reset,
  root,
  row,
  startAwsServer,
} from './support/phase3-inventory-controller-harness.mjs';

const retiredCommands = [
  {
    name: 'Inventory surge traffic',
    command: { kind: 'traffic', profile: 'inventory_surge' },
  },
  {
    name: 'Inventory reserved-concurrency increase',
    command: { kind: 'increase_capacity', function: 'inventory', reservedConcurrency: 32 },
  },
];

test('authenticated presenter API rejects retired overload controls before launch or mutation', { timeout: 30_000 }, async (t) => {
  const server = await startAwsServer();
  const originalFetch = globalThis.fetch;
  t.after(async () => {
    globalThis.fetch = originalFetch;
    server.closeAllConnections();
    await new Promise((resolveClose) => server.close(resolveClose));
  });
  awsEnvironment(server.address().port);
  globalThis.fetch = appFetch;

  const backendPath = pathToFileURL(resolve(root, '.artifacts/controller/backend/index.mjs')).href;
  const api = await import(`${backendPath}?portable-presenter-denial=${Date.now()}`);
  const workerPath = pathToFileURL(resolve(root, '.artifacts/controller/backend/worker.mjs')).href;
  const worker = await import(`${workerPath}?portable-presenter-denial=${Date.now()}`);

  for (const { name, command } of retiredCommands) {
    await t.test(name, async () => {
      reset();
      if (command.kind === 'increase_capacity') {
        // Exercise the authenticated boundary with a real readiness release,
        // so the old command cannot hide behind a readiness precondition.
        fixture.appMode = 'selected-variant';
        const readinessId = randomUUID();
        await call(api, 'PUT', `/api/actions/${readinessId}`, { kind: 'readiness', confirmQuiet: true }, 202);
        await worker.handler({ actionId: readinessId });
        assert.equal((await getAction(api, readinessId)).status, 'completed');
      }
      const id = randomUUID();
      const beforeState = structuredClone(row('STATE')?.data);
      const before = {
        appRequests: fixture.appRequests.length,
        businessMutations: fixture.businessMutations.length,
        invocations: fixture.invocations.length,
        concurrencyAttempts: fixture.concurrencyAttempts.length,
        concurrencyWrites: fixture.concurrencyWrites.length,
        aliasUpdates: fixture.aliasUpdates.length,
        checkpointObjects: fixture.checkpointObjects.length,
        mutations: fixture.mutations.length,
      };

      const response = await api.handler(httpEvent('PUT', `/api/actions/${id}`, command));
      assert.equal(response.statusCode, 400, response.body);
      assert.equal(JSON.parse(response.body).code, 'INVALID_COMMAND');

      const actionRead = await api.handler(httpEvent('GET', `/api/actions/${id}`));
      assert.equal(actionRead.statusCode, 404, actionRead.body);
      assert.equal(JSON.parse(actionRead.body).code, 'ACTION_NOT_FOUND');
      assert.deepEqual(row('STATE')?.data, beforeState, `${name} must not create a run action`);
      assert.equal(fixture.appRequests.length, before.appRequests, `${name} must not send business traffic`);
      assert.equal(fixture.businessMutations.length, before.businessMutations, `${name} must not mutate business data`);
      assert.equal(fixture.invocations.length, before.invocations, `${name} must not dispatch a worker`);
      assert.equal(fixture.concurrencyAttempts.length, before.concurrencyAttempts, `${name} must not attempt a concurrency write`);
      assert.equal(fixture.concurrencyWrites.length, before.concurrencyWrites, `${name} must not write concurrency`);
      assert.equal(fixture.aliasUpdates.length, before.aliasUpdates, `${name} must not update an alias`);
      assert.equal(fixture.checkpointObjects.length, before.checkpointObjects, `${name} must not capture a checkpoint`);
      assert.equal(fixture.mutations.length, before.mutations, `${name} must not mutate AWS or evidence`);
      assert.deepEqual(fixture.unhandled, [], 'the authenticated fixture must account for every provider request');
    });
  }
});
