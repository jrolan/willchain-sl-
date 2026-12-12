import test from "node:test";
import assert from "node:assert/strict";

import { connectWalletIdentity, subscribeWalletProvider } from "../lib/wallet-provider.mjs";

const address = "0x1111111111111111111111111111111111111111";
const challenge = {
  challenge_id: 17,
  address,
  chain_id: 31337,
  message: "WillChain Wallet Identity challenge",
};

function providerWith(responses) {
  const calls = [];
  return {
    calls,
    async request({ method, params }) {
      calls.push({ method, params });
      const response = responses[method];
      if (response instanceof Error) throw response;
      return typeof response === "function" ? response(calls) : response;
    },
  };
}

function apiStub() {
  const calls = [];
  return {
    calls,
    async createWalletChallenge(walletAddress, purpose) {
      calls.push({ method: "challenge", walletAddress, purpose });
      return { data: challenge };
    },
    async verifyWalletSignature(payload) {
      calls.push({ method: "verify", payload });
      return { data: { wallet_status: { linked: true } }, message: "Wallet linked." };
    },
  };
}

test("wallet linking checks the provider chain and account, then trusts backend verification", async () => {
  const provider = providerWith({
    eth_requestAccounts: [address],
    eth_chainId: "0x7a69",
    personal_sign: "0xsignature",
    eth_accounts: [address],
  });
  const api = apiStub();

  const result = await connectWalletIdentity(provider, api);

  assert.equal(result.data.wallet_status.linked, true);
  assert.equal(api.calls[0].method, "challenge");
  assert.equal(api.calls[0].purpose, "LINK");
  assert.deepEqual(api.calls[1], {
    method: "verify",
    payload: { challenge_id: 17, address, signature: "0xsignature" },
  });
  assert.equal(provider.calls.filter(({ method }) => method === "eth_chainId").length, 2);
});

test("a wrong chain is rejected before signing or backend verification", async () => {
  const provider = providerWith({
    eth_requestAccounts: [address],
    eth_chainId: "0x1",
  });
  const api = apiStub();

  await assert.rejects(connectWalletIdentity(provider, api), /Switch MetaMask to chain 31337/);
  assert.equal(provider.calls.some(({ method }) => method === "personal_sign"), false);
  assert.equal(api.calls.some(({ method }) => method === "verify"), false);
});

test("account or chain changes during signing prevent backend verification", async () => {
  const switchedAccount = providerWith({
    eth_requestAccounts: [address],
    eth_chainId: "0x7a69",
    personal_sign: "0xsignature",
    eth_accounts: ["0x2222222222222222222222222222222222222222"],
  });
  const accountApi = apiStub();
  await assert.rejects(connectWalletIdentity(switchedAccount, accountApi), /account changed/);
  assert.equal(accountApi.calls.some(({ method }) => method === "verify"), false);

  const switchedChain = providerWith({
    eth_requestAccounts: [address],
    eth_chainId: (calls) => calls.filter(({ method }) => method === "eth_chainId").length === 1 ? "0x7a69" : "0x1",
    personal_sign: "0xsignature",
    eth_accounts: [address],
  });
  const chainApi = apiStub();
  await assert.rejects(connectWalletIdentity(switchedChain, chainApi), /Switch MetaMask to chain 31337/);
  assert.equal(chainApi.calls.some(({ method }) => method === "verify"), false);
});

test("provider signing failures are propagated and no-provider calls fail closed", async () => {
  const provider = providerWith({
    eth_requestAccounts: [address],
    eth_chainId: "0x7a69",
    personal_sign: new Error("User rejected the request."),
  });
  const api = apiStub();
  await assert.rejects(connectWalletIdentity(provider, api), /User rejected/);
  assert.equal(api.calls.some(({ method }) => method === "verify"), false);
  await assert.rejects(connectWalletIdentity(undefined, api), /Install or enable MetaMask/);
});

test("provider account, chain, and disconnect events refresh and clean up listeners", () => {
  const listeners = new Map();
  const removed = [];
  const provider = {
    on(event, handler) {
      listeners.set(event, handler);
    },
    removeListener(event, handler) {
      removed.push(event);
      assert.equal(listeners.get(event), handler);
    },
  };
  const changes = [];
  const unsubscribe = subscribeWalletProvider(provider, (event) => changes.push(event));

  for (const event of ["accountsChanged", "chainChanged", "disconnect"]) {
    assert.equal(typeof listeners.get(event), "function");
    listeners.get(event)();
  }
  assert.deepEqual(changes, ["accountsChanged", "chainChanged", "disconnect"]);
  unsubscribe();
  assert.deepEqual(removed, ["accountsChanged", "chainChanged", "disconnect"]);
});
