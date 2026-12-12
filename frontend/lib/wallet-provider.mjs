const ADDRESS_PATTERN = /^0x[a-fA-F0-9]{40}$/;
const CHAIN_ID_PATTERN = /^0x[0-9a-f]+$/i;

function assertChain(provider, expectedChainId) {
  return provider.request({ method: "eth_chainId" }).then((chainId) => {
    if (
      typeof chainId !== "string"
      || !CHAIN_ID_PATTERN.test(chainId)
      || Number.parseInt(chainId, 16) !== expectedChainId
    ) {
      throw new Error(`Switch MetaMask to chain ${expectedChainId} and try again.`);
    }
  });
}

export async function connectWalletIdentity(provider, api) {
  if (!provider) throw new Error("Install or enable MetaMask to connect a wallet.");

  const accounts = await provider.request({ method: "eth_requestAccounts" });
  const address = Array.isArray(accounts) ? accounts[0] : null;
  if (typeof address !== "string" || !ADDRESS_PATTERN.test(address)) {
    throw new Error("No valid wallet account was selected.");
  }

  const { data: challenge } = await api.createWalletChallenge(address, "LINK");
  await assertChain(provider, challenge.chain_id);

  const signature = await provider.request({
    method: "personal_sign",
    params: [challenge.message, address],
  });
  if (typeof signature !== "string") {
    throw new Error("The wallet returned an invalid signature.");
  }

  const selectedAccounts = await provider.request({ method: "eth_accounts" });
  if (
    !Array.isArray(selectedAccounts)
    || selectedAccounts[0]?.toLowerCase() !== address.toLowerCase()
  ) {
    throw new Error("The selected wallet account changed. Start wallet verification again.");
  }
  await assertChain(provider, challenge.chain_id);

  return api.verifyWalletSignature({
    challenge_id: challenge.challenge_id,
    address,
    signature,
  });
}

export function subscribeWalletProvider(provider, onChange) {
  if (!provider?.on) return () => {};
  const events = ["accountsChanged", "chainChanged", "disconnect"];
  const handlers = Object.fromEntries(events.map((event) => [event, () => onChange(event)]));
  for (const event of events) provider.on(event, handlers[event]);
  return () => {
    for (const event of events) provider.removeListener?.(event, handlers[event]);
  };
}
