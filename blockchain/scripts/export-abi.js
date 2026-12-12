import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const directory = path.dirname(fileURLToPath(import.meta.url));
const root = path.join(directory, "..");
const repositoryRoot = path.join(directory, "..", "..");
const artifacts = [
  {
    name: "WillIntegrityRegistry",
    input: path.join(root, "artifacts", "contracts", "WillIntegrityRegistry.sol", "WillIntegrityRegistry.json"),
    output: path.join(repositoryRoot, "backend", "apps", "integrity", "contract_abi.json"),
  },
  {
    name: "WillWorkflowRegistry",
    input: path.join(root, "artifacts", "contracts", "WillWorkflowRegistry.sol", "WillWorkflowRegistry.json"),
    output: path.join(repositoryRoot, "backend", "apps", "workflow", "contract_abi.json"),
  },
];

for (const artifactPaths of artifacts) {
  const artifact = JSON.parse(fs.readFileSync(artifactPaths.input, "utf8"));
  fs.writeFileSync(artifactPaths.output, `${JSON.stringify(artifact.abi, null, 2)}\n`);
}
