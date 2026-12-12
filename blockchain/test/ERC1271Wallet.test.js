import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { network } from "hardhat";

describe("ERC-1271 wallet personal-sign integration", () => {
  it("accepts the EIP-191 digest and signature produced by personal_sign", async () => {
    const { ethers } = await network.getOrCreate();
    const [owner] = await ethers.getSigners();
    const wallet = await ethers.deployContract("MockERC1271Wallet", [owner.address]);
    await wallet.waitForDeployment();
    const { chainId } = await ethers.provider.getNetwork();
    const message = [
      "WillChain Wallet Identity",
      "Domain: localhost",
      "URI: http://localhost:3000",
      `Address: ${wallet.target}`,
      `Chain ID: ${chainId}`,
      "Purpose: LINK",
      "Nonce: integration-test-nonce",
      "Issued At: 2026-12-08T12:00:00+00:00",
      "Expires At: 2026-12-08T12:10:00+00:00",
    ].join("\n");
    const digest = ethers.hashMessage(message);
    const signature = await owner.signMessage(message);

    assert.equal(chainId, 31337n);
    assert.equal(await wallet.isValidSignature(digest, signature), "0x1626ba7e");
  });

  it("rejects a wrong digest, wrong signer, and malformed signature", async () => {
    const { ethers } = await network.getOrCreate();
    const [owner, other] = await ethers.getSigners();
    const wallet = await ethers.deployContract("MockERC1271Wallet", [owner.address]);
    await wallet.waitForDeployment();
    const message = "WillChain ERC-1271 signed message";
    const digest = ethers.hashMessage(message);
    const signature = await owner.signMessage(message);
    const invalid = "0xffffffff";

    assert.equal(await wallet.isValidSignature(ethers.id("different"), signature), invalid);
    assert.equal(await wallet.isValidSignature(digest, await other.signMessage(message)), invalid);
    assert.equal(await wallet.isValidSignature(digest, "0x1234"), invalid);
  });

  it("propagates wallet contract reverts so callers can fail closed", async () => {
    const { ethers } = await network.getOrCreate();
    const [owner] = await ethers.getSigners();
    const wallet = await ethers.deployContract("MockERC1271Wallet", [owner.address]);
    await wallet.waitForDeployment();
    await wallet.setShouldRevert(true);

    await assert.rejects(
      wallet.isValidSignature(ethers.id("message"), "0x" + "11".repeat(65)),
      /ForcedRevert/,
    );
  });
});
