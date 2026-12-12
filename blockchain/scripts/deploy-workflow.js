import { network } from "hardhat";

const { ethers } = await network.getOrCreate();
const networkInfo = await ethers.provider.getNetwork();
if (networkInfo.chainId !== 31337n) {
  throw new Error("WillWorkflowRegistry may only be deployed to the local Hardhat chain.");
}

const [administrator] = await ethers.getSigners();
const registry = await ethers.deployContract("WillWorkflowRegistry");
await registry.waitForDeployment();

console.log(`WillWorkflowRegistry: ${await registry.getAddress()}`);
console.log(`Chain ID: ${networkInfo.chainId}`);
console.log(`Administrator: ${administrator.address}`);
