const ADDRESS_PATTERN = /^0x[a-fA-F0-9]{40}$/;
const CHAIN_ID_PATTERN = /^0x[0-9a-f]+$/i;

async function assertChain(provider, expectedChainId) {
  const chainId = await provider.request({ method: "eth_chainId" });
  if (
    typeof chainId !== "string"
    || !CHAIN_ID_PATTERN.test(chainId)
    || Number.parseInt(chainId, 16) !== expectedChainId
  ) {
    throw new Error(`Switch MetaMask to chain ${expectedChainId} and try again.`);
  }
}

function expectedSigner(typedData) {
  const message = typedData?.message;
  const signer = message?.owner ?? message?.lawyer ?? message?.witness;
  if (typeof signer !== "string" || !ADDRESS_PATTERN.test(signer)) {
    throw new Error("The workflow approval does not identify a valid wallet signer.");
  }
  return signer;
}

export async function signWorkflowApproval(provider, typedData) {
  if (!provider) throw new Error("Install or enable MetaMask to approve this workflow.");
  const signer = expectedSigner(typedData);
  const chainId = Number(typedData?.domain?.chainId);
  if (!Number.isSafeInteger(chainId) || chainId < 1) {
    throw new Error("The workflow approval has an invalid chain ID.");
  }

  await assertChain(provider, chainId);
  const accounts = await provider.request({ method: "eth_requestAccounts" });
  const account = Array.isArray(accounts) ? accounts[0] : null;
  if (typeof account !== "string" || !ADDRESS_PATTERN.test(account)) {
    throw new Error("No valid wallet account was selected.");
  }
  if (account.toLowerCase() !== signer.toLowerCase()) {
    throw new Error("Select the wallet registered for this workflow approval.");
  }

  const signature = await provider.request({
    method: "eth_signTypedData_v4",
    params: [account, JSON.stringify(typedData)],
  });
  if (typeof signature !== "string" || !/^0x[0-9a-f]+$/i.test(signature)) {
    throw new Error("The wallet returned an invalid workflow signature.");
  }

  const currentAccounts = await provider.request({ method: "eth_accounts" });
  if (
    !Array.isArray(currentAccounts)
    || currentAccounts[0]?.toLowerCase() !== account.toLowerCase()
  ) {
    throw new Error("The selected wallet account changed. Start the approval again.");
  }
  await assertChain(provider, chainId);
  return signature;
}
