// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

contract MockERC1271Wallet {
    bytes4 private constant MAGIC_VALUE = 0x1626ba7e;
    bytes4 private constant INVALID_VALUE = 0xffffffff;

    address public owner;
    bool public shouldRevert;

    error ForcedRevert();

    constructor(address owner_) {
        owner = owner_;
    }

    function setShouldRevert(bool value) external {
        shouldRevert = value;
    }

    function isValidSignature(bytes32 hash, bytes calldata signature) external view returns (bytes4) {
        if (shouldRevert) revert ForcedRevert();
        if (signature.length != 65) return INVALID_VALUE;

        bytes32 r;
        bytes32 s;
        uint8 v;
        assembly ("memory-safe") {
            r := calldataload(signature.offset)
            s := calldataload(add(signature.offset, 32))
            v := byte(0, calldataload(add(signature.offset, 64)))
        }
        if (v < 27) v += 27;
        return ecrecover(hash, v, r, s) == owner ? MAGIC_VALUE : INVALID_VALUE;
    }
}
