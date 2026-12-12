import type { User } from "@/types/auth";

export type WalletProviderEvent = "accountsChanged" | "chainChanged" | "disconnect";

export interface EthereumProvider {
  request(payload: { method: string; params?: unknown[] }): Promise<unknown>;
  on?(event: WalletProviderEvent, handler: (...args: unknown[]) => void): void;
  removeListener?(event: WalletProviderEvent, handler: (...args: unknown[]) => void): void;
}

export interface WalletIdentityApi {
  createWalletChallenge(
    address: string,
    purpose: "LINK",
  ): Promise<{ data: { challenge_id: number; address: string; chain_id: number; message: string } }>;
  verifyWalletSignature(payload: {
    challenge_id: number;
    address: string;
    signature: string;
  }): Promise<{ data: User; message: string }>;
}

export function connectWalletIdentity(
  provider: EthereumProvider | undefined,
  api: WalletIdentityApi,
): Promise<{ data: User; message: string }>;

export function subscribeWalletProvider(
  provider: EthereumProvider | undefined,
  onChange: (event: WalletProviderEvent) => void,
): () => void;
