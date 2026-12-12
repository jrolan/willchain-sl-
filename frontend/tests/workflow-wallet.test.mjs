import test from "node:test";
import assert from "node:assert/strict";

import { signWorkflowApproval } from "../lib/workflow-wallet.mjs";

const address = "0x1111111111111111111111111111111111111111";
const typedData = {
  domain: { chainId: 31337, verifyingContract: "0x2222222222222222222222222222222222222222" },
  message: { owner: address, nonce: 0, deadline: 2000000000 },
  primaryType: "WillFinalization",
  types: {},
};

function fakeProvider(responses) {
  const calls = [];
  return {
    calls,
    async request({ method, params }) {
      calls.push({ method, params });
      const value = responses[method];
      if (value instanceof Error) throw value;
      return typeof value === "function" ? value(calls) : value;
    },
  };
}

test("workflow approval signs exact typed data only on its configured account and chain", async () => {
  const provider = fakeProvider({
    eth_chainId: "0x7a69",
    eth_requestAccounts: [address],
    eth_signTypedData_v4: `0x${"ab".repeat(65)}`,
    eth_accounts: [address],
  });

  assert.equal(await signWorkflowApproval(provider, typedData), `0x${"ab".repeat(65)}`);
  assert.deepEqual(provider.calls.find(({ method }) => method === "eth_signTypedData_v4"), {
    method: "eth_signTypedData_v4",
    params: [address, JSON.stringify(typedData)],
  });
});

test("workflow approval fails closed for wrong chain, wrong account, disconnection, and user rejection", async () => {
  const wrongChain = fakeProvider({ eth_chainId: "0x1" });
  await assert.rejects(signWorkflowApproval(wrongChain, typedData), /Switch MetaMask/);
  assert.equal(wrongChain.calls.some(({ method }) => method === "eth_signTypedData_v4"), false);

  const wrongAccount = fakeProvider({
    eth_chainId: "0x7a69",
    eth_requestAccounts: ["0x3333333333333333333333333333333333333333"],
  });
  await assert.rejects(signWorkflowApproval(wrongAccount, typedData), /registered for this workflow/);

  const disconnected = fakeProvider({
    eth_chainId: "0x7a69",
    eth_requestAccounts: [address],
    eth_signTypedData_v4: `0x${"ab".repeat(65)}`,
    eth_accounts: [],
  });
  await assert.rejects(signWorkflowApproval(disconnected, typedData), /account changed/);

  const rejected = fakeProvider({
    eth_chainId: "0x7a69",
    eth_requestAccounts: [address],
    eth_signTypedData_v4: new Error("User rejected the request."),
  });
  await assert.rejects(signWorkflowApproval(rejected, typedData), /User rejected/);
});
