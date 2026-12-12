import type { EthereumProvider } from "@/lib/wallet-provider.mjs";

export interface WorkflowTypedData {
  types: Record<string, Array<{ name: string; type: string }>>;
  primaryType: string;
  domain: {
    chainId: number;
    verifyingContract: string;
    [key: string]: unknown;
  };
  message: Record<string, string | number>;
}

export function signWorkflowApproval(
  provider: EthereumProvider | undefined,
  typedData: WorkflowTypedData,
): Promise<string>;
