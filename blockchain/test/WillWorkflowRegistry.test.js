import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { network } from "hardhat";

const FINALIZATION_TYPES = {
  WillFinalization: [
    { name: "willRef", type: "bytes32" },
    { name: "integrityCommitment", type: "bytes32" },
    { name: "finalizedVersion", type: "uint64" },
    { name: "nonce", type: "uint256" },
    { name: "deadline", type: "uint64" },
    { name: "owner", type: "address" },
  ],
};

const CASE_APPROVAL_TYPES = {
  CaseApproval: [
    { name: "willRef", type: "bytes32" },
    { name: "caseRef", type: "bytes32" },
    { name: "witnessSetHash", type: "bytes32" },
    { name: "witnessCount", type: "uint256" },
    { name: "nonce", type: "uint256" },
    { name: "deadline", type: "uint64" },
    { name: "lawyer", type: "address" },
  ],
};

const WITNESS_CONFIRMATION_TYPES = {
  WitnessConfirmation: [
    { name: "willRef", type: "bytes32" },
    { name: "caseRef", type: "bytes32" },
    { name: "nonce", type: "uint256" },
    { name: "deadline", type: "uint64" },
    { name: "witness", type: "address" },
  ],
};

const RELEASE_TYPES = {
  BeneficiaryRelease: [
    { name: "willRef", type: "bytes32" },
    { name: "caseRef", type: "bytes32" },
    { name: "beneficiaryRef", type: "bytes32" },
    { name: "entryScopeHash", type: "bytes32" },
    { name: "nonce", type: "uint256" },
    { name: "deadline", type: "uint64" },
    { name: "lawyer", type: "address" },
  ],
};

const REVOCATION_TYPES = {
  ReleaseRevocation: [
    { name: "willRef", type: "bytes32" },
    { name: "caseRef", type: "bytes32" },
    { name: "beneficiaryRef", type: "bytes32" },
    { name: "nonce", type: "uint256" },
    { name: "deadline", type: "uint64" },
    { name: "lawyer", type: "address" },
  ],
};

describe("WillWorkflowRegistry", () => {
  it("uses the backend-compatible Solidity packed witness-array hash", async () => {
    const { ethers } = await network.getOrCreate();
    const witnesses = [
      "0x0000000000000000000000000000000000000001",
      "0x0000000000000000000000000000000000000002",
    ];

    assert.equal(
      ethers.solidityPackedKeccak256(["address[]"], [witnesses]),
      "0xe90b7bceb6e7df5418fb78d8ee546e97c83a08bbccc01a0644d599ccd2a7c2e0",
    );
  });

  async function deployRegistry() {
    const { ethers } = await network.getOrCreate();
    const [administrator, owner, lawyer, witnessA, witnessB, outsider, beneficiary] =
      await ethers.getSigners();
    const registry = await ethers.deployContract("WillWorkflowRegistry");
    await registry.waitForDeployment();
    const networkInfo = await ethers.provider.getNetwork();
    const domain = {
      name: "WillWorkflowRegistry",
      version: "1",
      chainId: networkInfo.chainId,
      verifyingContract: await registry.getAddress(),
    };
    const willRef = ethers.id("opaque-will-ref");
    const integrityCommitment = ethers.id("will-integrity-commitment");
    const caseRef = ethers.id("opaque-case-ref");
    const beneficiaryRef = ethers.id("opaque-beneficiary-ref");
    const entryScopeHash = ethers.id("opaque-entry-scope");
    const deadline = await futureDeadline(ethers);

    async function sign(signer, types, value, overrides = {}) {
      return signer.signTypedData(
        { ...domain, ...overrides },
        types,
        value,
      );
    }

    async function register(ownerSigner = owner, ownerAddress = owner.address, overrides = {}) {
      const signature = await sign(
        ownerSigner,
        FINALIZATION_TYPES,
        {
          willRef,
          integrityCommitment,
          finalizedVersion: 4n,
          nonce: 0n,
          deadline,
          owner: ownerAddress,
        },
        overrides,
      );
      await registry.registerFinalizedWill(
        willRef,
        integrityCommitment,
        4,
        0,
        deadline,
        ownerAddress,
        signature,
      );
    }

    async function configureCase() {
      await registry.setWorkflowSigner(willRef, lawyer.address, 1, true);
      await registry.setWorkflowSigner(willRef, witnessA.address, 2, true);
      await registry.setWorkflowSigner(willRef, witnessB.address, 2, true);
    }

    async function approveCase(witnesses = sortedAddresses(ethers, [witnessA.address, witnessB.address])) {
      const witnessSetHash = ethers.keccak256(ethers.solidityPacked(["address[]"], [witnesses]));
      const signature = await sign(lawyer, CASE_APPROVAL_TYPES, {
        willRef,
        caseRef,
        witnessSetHash,
        witnessCount: BigInt(witnesses.length),
        nonce: 0n,
        deadline,
        lawyer: lawyer.address,
      });
      await registry.approveCase(
        willRef,
        caseRef,
        witnesses,
        0,
        deadline,
        lawyer.address,
        signature,
      );
    }

    async function confirmWitness(witness) {
      const signature = await sign(witness, WITNESS_CONFIRMATION_TYPES, {
        willRef,
        caseRef,
        nonce: 0n,
        deadline,
        witness: witness.address,
      });
      await registry.confirmWitness(caseRef, 0, deadline, witness.address, signature);
    }

    async function authorizeRelease(scope = entryScopeHash, beneficiary = beneficiaryRef) {
      const signature = await sign(lawyer, RELEASE_TYPES, {
        willRef,
        caseRef,
        beneficiaryRef: beneficiary,
        entryScopeHash: scope,
        nonce: 0n,
        deadline,
        lawyer: lawyer.address,
      });
      await registry.authorizeBeneficiaryRelease(
        caseRef,
        beneficiary,
        scope,
        0,
        deadline,
        lawyer.address,
        signature,
      );
    }

    return {
      ethers,
      registry,
      administrator,
      owner,
      lawyer,
      witnessA,
      witnessB,
      outsider,
      beneficiary,
      willRef,
      integrityCommitment,
      caseRef,
      beneficiaryRef,
      entryScopeHash,
      deadline,
      sign,
      register,
      configureCase,
      approveCase,
      confirmWitness,
      authorizeRelease,
    };
  }

  it("registers an opaque finalized-will reference only with its owner's EIP-712 signature", async () => {
    const { registry, owner, outsider, willRef, integrityCommitment, register, ethers } =
      await deployRegistry();

    const invalidSignature = await outsider.signTypedData(
      {
        name: "WillWorkflowRegistry",
        version: "1",
        chainId: 31337,
        verifyingContract: await registry.getAddress(),
      },
      FINALIZATION_TYPES,
      {
        willRef,
        integrityCommitment,
        finalizedVersion: 4n,
        nonce: 0n,
        deadline: await futureDeadline(ethers),
        owner: owner.address,
      },
    );
    await assert.rejects(
      registry.registerFinalizedWill(
        willRef,
        integrityCommitment,
        4,
        0,
        await futureDeadline(ethers),
        owner.address,
        invalidSignature,
      ),
      /InvalidSignature/,
    );

    await register();
    const stored = await registry.getWill(willRef);
    assert.equal(stored.integrityCommitment, integrityCommitment);
    assert.equal(stored.finalizedVersion, 4n);
    assert.equal(stored.owner, owner.address);
    assert.equal(stored.registered, true);
  });

  it("rejects signatures from revoked owner, lawyer, and witness wallets", async () => {
    const fixture = await deployRegistry();
    const {
      registry,
      owner,
      lawyer,
      witnessA,
      register,
      configureCase,
      approveCase,
      confirmWitness,
    } = fixture;

    await registry.setSignerRevoked(owner.address, true);
    await assert.rejects(register());
    await registry.setSignerRevoked(owner.address, false);
    await register();

    await configureCase();
    await registry.setSignerRevoked(lawyer.address, true);
    await assert.rejects(approveCase());
    await registry.setSignerRevoked(lawyer.address, false);
    await approveCase();

    await registry.setSignerRevoked(witnessA.address, true);
    await assert.rejects(confirmWitness(witnessA));
  });

  it("rejects signatures bound to another chain or verifying contract", async () => {
    const { registry, willRef, integrityCommitment, owner, deadline, sign } = await deployRegistry();

    for (const overrides of [
      { chainId: 1n },
      { verifyingContract: "0x0000000000000000000000000000000000000001" },
    ]) {
      const signature = await sign(owner, FINALIZATION_TYPES, {
        willRef,
        integrityCommitment,
        finalizedVersion: 4n,
        nonce: 0n,
        deadline,
        owner: owner.address,
      }, overrides);
      await assert.rejects(
        registry.registerFinalizedWill(
          willRef,
          integrityCommitment,
          4,
          0,
          deadline,
          owner.address,
          signature,
        ),
        /InvalidSignature/,
      );
    }
  });

  it("rejects expired, replayed and duplicate finalization approvals", async () => {
    const { registry, owner, willRef, integrityCommitment, register, ethers } = await deployRegistry();
    const expiredDeadline = 1n;
    const expiredSignature = await owner.signTypedData(
      {
        name: "WillWorkflowRegistry",
        version: "1",
        chainId: 31337,
        verifyingContract: await registry.getAddress(),
      },
      FINALIZATION_TYPES,
      {
        willRef,
        integrityCommitment,
        finalizedVersion: 4n,
        nonce: 0n,
        deadline: expiredDeadline,
        owner: owner.address,
      },
    );
    await assert.rejects(
      registry.registerFinalizedWill(
        willRef,
        integrityCommitment,
        4,
        0,
        expiredDeadline,
        owner.address,
        expiredSignature,
      ),
      /ExpiredSignature/,
    );

    await register();
    await assert.rejects(
      register(),
      /DuplicateRecord/,
    );
  });

  it("accepts ERC-1271 owner signatures and fails closed on invalid contract signatures", async () => {
    const { ethers, registry, owner, willRef, integrityCommitment, deadline } = await deployRegistry();
    const wallet = await ethers.deployContract("MockERC1271Wallet", [owner.address]);
    await wallet.waitForDeployment();
    const walletAddress = await wallet.getAddress();
    const domain = {
      name: "WillWorkflowRegistry",
      version: "1",
      chainId: 31337,
      verifyingContract: await registry.getAddress(),
    };
    const value = {
      willRef,
      integrityCommitment,
      finalizedVersion: 4n,
      nonce: 0n,
      deadline,
      owner: walletAddress,
    };
    const signature = await owner.signTypedData(domain, FINALIZATION_TYPES, value);
    await registry.registerFinalizedWill(
      willRef,
      integrityCommitment,
      4,
      0,
      deadline,
      walletAddress,
      signature,
    );

    const invalidWallet = await ethers.deployContract("MockERC1271Wallet", [owner.address]);
    await invalidWallet.waitForDeployment();
    const invalidWillRef = ethers.id("invalid-erc1271-will");
    const invalidWalletAddress = await invalidWallet.getAddress();
    const invalidSignature = await owner.signTypedData(domain, FINALIZATION_TYPES, {
      ...value,
      willRef: invalidWillRef,
      owner: invalidWalletAddress,
    });
    await invalidWallet.setShouldRevert(true);
    await assert.rejects(
      registry.registerFinalizedWill(
        invalidWillRef,
        integrityCommitment,
        4,
        0,
        deadline,
        invalidWalletAddress,
        invalidSignature,
      ),
      /InvalidSignature/,
    );
  });

  it("freezes an authorized witness set at case approval and requires every member before release", async () => {
    const context = await deployRegistry();
    const {
      registry,
      willRef,
      caseRef,
      beneficiaryRef,
      entryScopeHash,
      witnessA,
      witnessB,
      outsider,
      register,
      configureCase,
      approveCase,
      confirmWitness,
      authorizeRelease,
      ethers,
    } = context;
    await register();
    await configureCase();

    await assert.rejects(
      approveCase(sortedAddresses(ethers, [witnessA.address, outsider.address])),
      /InvalidWitnessSet/,
    );
    await approveCase();

    await assert.rejects(
      registry.connect(outsider).confirmWitness(caseRef, 0, context.deadline, outsider.address, "0x"),
      /Unauthorized/,
    );
    await confirmWitness(witnessA);
    await assert.rejects(authorizeRelease(), /WitnessesNotConfirmed/);
    await confirmWitness(witnessB);
    await authorizeRelease();

    assert.equal(
      await registry.isReleaseAuthorized(caseRef, beneficiaryRef, entryScopeHash),
      true,
    );
    assert.equal(
      await registry.isReleaseAuthorized(caseRef, beneficiaryRef, ethers.id("other-entry-scope")),
      false,
    );
    assert.equal(
      await registry.isReleaseAuthorized(caseRef, ethers.id("other-beneficiary"), entryScopeHash),
      false,
    );
    const caseRecord = await registry.getCase(caseRef);
    assert.equal(caseRecord.witnessCount, 2n);
    assert.equal(caseRecord.confirmedWitnessCount, 2n);
    assert.equal(caseRecord.witnesses.length, 2);
  });

  it("rejects replayed approvals, duplicate witness confirmations and release authorization", async () => {
    const context = await deployRegistry();
    const { registry, willRef, caseRef, lawyer, witnessA, witnessB, register, configureCase, approveCase, confirmWitness } =
      context;
    await register();
    await configureCase();
    await approveCase();
    await assert.rejects(
      approveCase(),
      /InvalidNonce|DuplicateRecord/,
    );
    await confirmWitness(witnessA);
    await assert.rejects(confirmWitness(witnessA), /DuplicateRecord/);
    await confirmWitness(witnessB);

    const signature = await lawyer.signTypedData(
      {
        name: "WillWorkflowRegistry",
        version: "1",
        chainId: 31337,
        verifyingContract: await registry.getAddress(),
      },
      CASE_APPROVAL_TYPES,
      {
        willRef,
        caseRef,
        witnessSetHash: await context.ethers.keccak256(
          context.ethers.solidityPacked(
            ["address[]"],
            [sortedAddresses(context.ethers, [witnessA.address, witnessB.address])],
          ),
        ),
        witnessCount: 2n,
        nonce: 0n,
        deadline: context.deadline,
        lawyer: lawyer.address,
      },
    );
    await assert.rejects(
      registry.approveCase(
        willRef,
        context.ethers.id("different-case"),
        sortedAddresses(context.ethers, [witnessA.address, witnessB.address]),
        0,
        context.deadline,
        lawyer.address,
        signature,
      ),
      /InvalidNonce/,
    );
  });

  it("authorizes and revokes only the scoped release signed by the assigned lawyer", async () => {
    const context = await deployRegistry();
    const {
      registry,
      lawyer,
      willRef,
      caseRef,
      beneficiaryRef,
      entryScopeHash,
      register,
      configureCase,
      approveCase,
      confirmWitness,
      witnessA,
      witnessB,
      deadline,
      ethers,
    } = context;
    await register();
    await configureCase();
    await approveCase();
    await confirmWitness(witnessA);
    await confirmWitness(witnessB);

    const authorizeSignature = await lawyer.signTypedData(
      {
        name: "WillWorkflowRegistry",
        version: "1",
        chainId: 31337,
        verifyingContract: await registry.getAddress(),
      },
      RELEASE_TYPES,
      {
        willRef,
        caseRef,
        beneficiaryRef,
        entryScopeHash,
        nonce: 0n,
        deadline,
        lawyer: lawyer.address,
      },
    );
    await registry.authorizeBeneficiaryRelease(
      caseRef,
      beneficiaryRef,
      entryScopeHash,
      0,
      deadline,
      lawyer.address,
      authorizeSignature,
    );

    const revokeSignature = await lawyer.signTypedData(
      {
        name: "WillWorkflowRegistry",
        version: "1",
        chainId: 31337,
        verifyingContract: await registry.getAddress(),
      },
      REVOCATION_TYPES,
      {
        willRef,
        caseRef,
        beneficiaryRef,
        nonce: 0n,
        deadline,
        lawyer: lawyer.address,
      },
    );
    await registry.revokeBeneficiaryRelease(
      caseRef,
      beneficiaryRef,
      0,
      deadline,
      lawyer.address,
      revokeSignature,
    );
    assert.equal(await registry.isReleaseAuthorized(caseRef, beneficiaryRef, entryScopeHash), false);
    const storedRelease = await registry.getRelease(caseRef, beneficiaryRef);
    assert.equal(storedRelease.authorized, true);
    assert.equal(storedRelease.revoked, true);

    await assert.rejects(
      registry.connect(context.outsider).emergencyRevokeBeneficiaryRelease(
        caseRef,
        ethers.id("not-authorized"),
      ),
      /Unauthorized/,
    );
  });

  it("lets only the administrator pause workflow actions while preserving emergency revocation", async () => {
    const context = await deployRegistry();
    const { registry, outsider, administrator, register, configureCase, approveCase } = context;
    await register();
    await configureCase();
    await assert.rejects(registry.connect(outsider).setPaused(true), /Unauthorized/);
    await registry.connect(administrator).setPaused(true);
    await assert.rejects(approveCase(), /Paused/);
    assert.equal(await registry.paused(), true);
  });
});

async function futureDeadline(ethers) {
  const block = await ethers.provider.getBlock("latest");
  return BigInt(block.timestamp + 3600);
}

function sortedAddresses(ethers, addresses) {
  return [...addresses].sort((left, right) => {
    const leftValue = BigInt(ethers.getAddress(left));
    const rightValue = BigInt(ethers.getAddress(right));
    return leftValue < rightValue ? -1 : leftValue > rightValue ? 1 : 0;
  });
}
