// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

interface IERC1271WorkflowWallet {
    function isValidSignature(bytes32 hash, bytes calldata signature) external view returns (bytes4);
}

contract WillWorkflowRegistry {
    bytes4 private constant ERC1271_MAGIC_VALUE = 0x1626ba7e;
    bytes32 private constant EIP712_DOMAIN_TYPEHASH =
        keccak256("EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)");
    bytes32 private constant NAME_HASH = keccak256("WillWorkflowRegistry");
    bytes32 private constant VERSION_HASH = keccak256("1");
    bytes32 private constant FINALIZATION_TYPEHASH = keccak256(
        "WillFinalization(bytes32 willRef,bytes32 integrityCommitment,uint64 finalizedVersion,uint256 nonce,uint64 deadline,address owner)"
    );
    bytes32 private constant CASE_APPROVAL_TYPEHASH = keccak256(
        "CaseApproval(bytes32 willRef,bytes32 caseRef,bytes32 witnessSetHash,uint256 witnessCount,uint256 nonce,uint64 deadline,address lawyer)"
    );
    bytes32 private constant WITNESS_CONFIRMATION_TYPEHASH = keccak256(
        "WitnessConfirmation(bytes32 willRef,bytes32 caseRef,uint256 nonce,uint64 deadline,address witness)"
    );
    bytes32 private constant RELEASE_AUTHORIZATION_TYPEHASH = keccak256(
        "BeneficiaryRelease(bytes32 willRef,bytes32 caseRef,bytes32 beneficiaryRef,bytes32 entryScopeHash,uint256 nonce,uint64 deadline,address lawyer)"
    );
    bytes32 private constant RELEASE_REVOCATION_TYPEHASH = keccak256(
        "ReleaseRevocation(bytes32 willRef,bytes32 caseRef,bytes32 beneficiaryRef,uint256 nonce,uint64 deadline,address lawyer)"
    );
    bytes32 private constant FINALIZATION_ACTION = keccak256("WillFinalization");
    bytes32 private constant CASE_APPROVAL_ACTION = keccak256("CaseApproval");
    bytes32 private constant WITNESS_CONFIRMATION_ACTION = keccak256("WitnessConfirmation");
    bytes32 private constant RELEASE_AUTHORIZATION_ACTION = keccak256("BeneficiaryRelease");
    bytes32 private constant RELEASE_REVOCATION_ACTION = keccak256("ReleaseRevocation");

    uint8 public constant LAWYER_ROLE = 1;
    uint8 public constant WITNESS_ROLE = 2;

    struct WillRecord {
        bytes32 integrityCommitment;
        uint64 finalizedVersion;
        address owner;
        bool registered;
    }

    struct CaseRecord {
        bytes32 willRef;
        address lawyer;
        uint32 witnessCount;
        uint32 confirmedWitnessCount;
        bool approved;
        address[] witnesses;
    }

    struct ReleaseRecord {
        bytes32 entryScopeHash;
        bool authorized;
        bool revoked;
    }

    address public administrator;
    bool public paused;
    mapping(address => bool) public revokedSigners;
    mapping(bytes32 => WillRecord) private wills;
    mapping(bytes32 => CaseRecord) private cases;
    mapping(bytes32 => mapping(address => mapping(uint8 => bool))) public workflowSigners;
    mapping(address => mapping(bytes32 => uint256)) public nonces;
    mapping(bytes32 => mapping(address => bool)) private caseWitnesses;
    mapping(bytes32 => mapping(address => bool)) private confirmedWitnesses;
    mapping(bytes32 => mapping(bytes32 => ReleaseRecord)) private releases;

    error Unauthorized();
    error InvalidAddress();
    error InvalidIdentifier();
    error InvalidCommitment();
    error InvalidSignature();
    error InvalidNonce();
    error ExpiredSignature();
    error DuplicateRecord();
    error WillNotFound();
    error CaseNotFound();
    error ReleaseNotFound();
    error InvalidRole();
    error InvalidWitnessSet();
    error WitnessesNotConfirmed();
    error InvalidScope();
    error AlreadyRevoked();
    error Paused();

    event AdministratorTransferred(address indexed previousAdministrator, address indexed newAdministrator);
    event WorkflowSignerUpdated(bytes32 indexed willRef, address indexed signer, uint8 indexed role, bool enabled);
    event SignerRevocationUpdated(address indexed signer, bool revoked);
    event WillRegistered(
        bytes32 indexed willRef,
        bytes32 integrityCommitment,
        uint64 finalizedVersion,
        address indexed owner
    );
    event CaseApproved(
        bytes32 indexed willRef,
        bytes32 indexed caseRef,
        address indexed lawyer,
        bytes32 witnessSetHash,
        uint256 witnessCount
    );
    event WitnessConfirmed(bytes32 indexed willRef, bytes32 indexed caseRef, address indexed witness);
    event BeneficiaryReleaseAuthorized(
        bytes32 indexed willRef,
        bytes32 indexed caseRef,
        bytes32 indexed beneficiaryRef,
        bytes32 entryScopeHash,
        address lawyer
    );
    event BeneficiaryReleaseRevoked(
        bytes32 indexed willRef,
        bytes32 indexed caseRef,
        bytes32 indexed beneficiaryRef,
        address actor,
        bool emergency
    );
    event PauseUpdated(bool paused, address indexed actor);

    constructor() {
        administrator = msg.sender;
        emit AdministratorTransferred(address(0), msg.sender);
    }

    modifier onlyAdministrator() {
        if (msg.sender != administrator) revert Unauthorized();
        _;
    }

    modifier whenNotPaused() {
        if (paused) revert Paused();
        _;
    }

    function transferAdministrator(address newAdministrator) external onlyAdministrator {
        if (newAdministrator == address(0)) revert InvalidAddress();
        address previous = administrator;
        administrator = newAdministrator;
        emit AdministratorTransferred(previous, newAdministrator);
    }

    function setPaused(bool value) external onlyAdministrator {
        paused = value;
        emit PauseUpdated(value, msg.sender);
    }

    function setSignerRevoked(address signer, bool revoked) external onlyAdministrator {
        if (signer == address(0)) revert InvalidAddress();
        revokedSigners[signer] = revoked;
        emit SignerRevocationUpdated(signer, revoked);
    }

    function setWorkflowSigner(bytes32 willRef, address signer, uint8 role, bool enabled)
        external
        onlyAdministrator
    {
        if (willRef == bytes32(0)) revert InvalidIdentifier();
        if (signer == address(0)) revert InvalidAddress();
        if (role != LAWYER_ROLE && role != WITNESS_ROLE) revert InvalidRole();
        if (!wills[willRef].registered) revert WillNotFound();
        if (enabled && revokedSigners[signer]) revert Unauthorized();
        workflowSigners[willRef][signer][role] = enabled;
        emit WorkflowSignerUpdated(willRef, signer, role, enabled);
    }

    function registerFinalizedWill(
        bytes32 willRef,
        bytes32 integrityCommitment,
        uint64 finalizedVersion,
        uint256 nonce,
        uint64 deadline,
        address owner,
        bytes calldata signature
    ) external whenNotPaused {
        if (willRef == bytes32(0)) revert InvalidIdentifier();
        if (integrityCommitment == bytes32(0) || finalizedVersion == 0) revert InvalidCommitment();
        if (owner == address(0)) revert InvalidAddress();
        if (revokedSigners[owner]) revert Unauthorized();
        if (wills[willRef].registered) revert DuplicateRecord();
        _checkNonce(owner, FINALIZATION_ACTION, nonce, deadline);

        bytes32 structHash = keccak256(
            abi.encode(
                FINALIZATION_TYPEHASH,
                willRef,
                integrityCommitment,
                finalizedVersion,
                nonce,
                deadline,
                owner
            )
        );
        _requireValidSignature(owner, _hashTypedData(structHash), signature);
        _consumeNonce(owner, FINALIZATION_ACTION);

        wills[willRef] = WillRecord(integrityCommitment, finalizedVersion, owner, true);
        emit WillRegistered(willRef, integrityCommitment, finalizedVersion, owner);
    }

    function approveCase(
        bytes32 willRef,
        bytes32 caseRef,
        address[] calldata witnesses,
        uint256 nonce,
        uint64 deadline,
        address lawyer,
        bytes calldata signature
    ) external whenNotPaused {
        if (caseRef == bytes32(0)) revert InvalidIdentifier();
        if (!wills[willRef].registered) revert WillNotFound();
        if (cases[caseRef].approved) revert DuplicateRecord();
        if (revokedSigners[lawyer]) revert Unauthorized();
        if (!workflowSigners[willRef][lawyer][LAWYER_ROLE]) revert Unauthorized();
        if (witnesses.length == 0 || witnesses.length > type(uint32).max) revert InvalidWitnessSet();
        _checkNonce(lawyer, CASE_APPROVAL_ACTION, nonce, deadline);

        address previous;
        for (uint256 i = 0; i < witnesses.length; i++) {
            address witness = witnesses[i];
            if (
                witness == address(0)
                    || (i > 0 && uint160(witness) <= uint160(previous))
                    || revokedSigners[witness]
                    || !workflowSigners[willRef][witness][WITNESS_ROLE]
            ) revert InvalidWitnessSet();
            previous = witness;
        }

        bytes32 witnessSetHash = keccak256(abi.encodePacked(witnesses));
        bytes32 structHash = keccak256(
            abi.encode(
                CASE_APPROVAL_TYPEHASH,
                willRef,
                caseRef,
                witnessSetHash,
                witnesses.length,
                nonce,
                deadline,
                lawyer
            )
        );
        _requireValidSignature(lawyer, _hashTypedData(structHash), signature);
        _consumeNonce(lawyer, CASE_APPROVAL_ACTION);

        CaseRecord storage caseRecord = cases[caseRef];
        caseRecord.willRef = willRef;
        caseRecord.lawyer = lawyer;
        caseRecord.witnessCount = uint32(witnesses.length);
        caseRecord.approved = true;
        for (uint256 i = 0; i < witnesses.length; i++) {
            caseRecord.witnesses.push(witnesses[i]);
            caseWitnesses[caseRef][witnesses[i]] = true;
        }
        emit CaseApproved(willRef, caseRef, lawyer, witnessSetHash, witnesses.length);
    }

    function confirmWitness(
        bytes32 caseRef,
        uint256 nonce,
        uint64 deadline,
        address witness,
        bytes calldata signature
    ) external whenNotPaused {
        CaseRecord storage caseRecord = cases[caseRef];
        if (!caseRecord.approved) revert CaseNotFound();
        if (revokedSigners[witness]) revert Unauthorized();
        if (!caseWitnesses[caseRef][witness]) revert Unauthorized();
        if (confirmedWitnesses[caseRef][witness]) revert DuplicateRecord();
        _checkNonce(witness, WITNESS_CONFIRMATION_ACTION, nonce, deadline);

        bytes32 structHash = keccak256(
            abi.encode(
                WITNESS_CONFIRMATION_TYPEHASH,
                caseRecord.willRef,
                caseRef,
                nonce,
                deadline,
                witness
            )
        );
        _requireValidSignature(witness, _hashTypedData(structHash), signature);
        _consumeNonce(witness, WITNESS_CONFIRMATION_ACTION);

        confirmedWitnesses[caseRef][witness] = true;
        caseRecord.confirmedWitnessCount += 1;
        emit WitnessConfirmed(caseRecord.willRef, caseRef, witness);
    }

    function authorizeBeneficiaryRelease(
        bytes32 caseRef,
        bytes32 beneficiaryRef,
        bytes32 entryScopeHash,
        uint256 nonce,
        uint64 deadline,
        address lawyer,
        bytes calldata signature
    ) external whenNotPaused {
        CaseRecord storage caseRecord = cases[caseRef];
        if (!caseRecord.approved) revert CaseNotFound();
        if (beneficiaryRef == bytes32(0) || entryScopeHash == bytes32(0)) revert InvalidScope();
        if (
            revokedSigners[lawyer]
                || caseRecord.lawyer != lawyer
                || !workflowSigners[caseRecord.willRef][lawyer][LAWYER_ROLE]
        ) {
            revert Unauthorized();
        }
        if (caseRecord.confirmedWitnessCount != caseRecord.witnessCount) revert WitnessesNotConfirmed();
        ReleaseRecord storage releaseRecord = releases[caseRef][beneficiaryRef];
        if (releaseRecord.authorized) revert DuplicateRecord();
        _checkNonce(lawyer, RELEASE_AUTHORIZATION_ACTION, nonce, deadline);

        bytes32 structHash = keccak256(
            abi.encode(
                RELEASE_AUTHORIZATION_TYPEHASH,
                caseRecord.willRef,
                caseRef,
                beneficiaryRef,
                entryScopeHash,
                nonce,
                deadline,
                lawyer
            )
        );
        _requireValidSignature(lawyer, _hashTypedData(structHash), signature);
        _consumeNonce(lawyer, RELEASE_AUTHORIZATION_ACTION);

        releaseRecord.entryScopeHash = entryScopeHash;
        releaseRecord.authorized = true;
        releaseRecord.revoked = false;
        emit BeneficiaryReleaseAuthorized(
            caseRecord.willRef,
            caseRef,
            beneficiaryRef,
            entryScopeHash,
            lawyer
        );
    }

    function revokeBeneficiaryRelease(
        bytes32 caseRef,
        bytes32 beneficiaryRef,
        uint256 nonce,
        uint64 deadline,
        address lawyer,
        bytes calldata signature
    ) external whenNotPaused {
        CaseRecord storage caseRecord = cases[caseRef];
        if (!caseRecord.approved) revert CaseNotFound();
        if (
            revokedSigners[lawyer]
                || caseRecord.lawyer != lawyer
                || !workflowSigners[caseRecord.willRef][lawyer][LAWYER_ROLE]
        ) {
            revert Unauthorized();
        }
        _revokeRelease(caseRecord, caseRef, beneficiaryRef, lawyer, false, nonce, deadline, signature);
    }

    function emergencyRevokeBeneficiaryRelease(bytes32 caseRef, bytes32 beneficiaryRef)
        external
        onlyAdministrator
    {
        CaseRecord storage caseRecord = cases[caseRef];
        if (!caseRecord.approved) revert CaseNotFound();
        _revokeRelease(caseRecord, caseRef, beneficiaryRef, msg.sender, true, 0, 0, "");
    }

    function getWill(bytes32 willRef)
        external
        view
        returns (bytes32 integrityCommitment, uint64 finalizedVersion, address owner, bool registered)
    {
        WillRecord memory record = wills[willRef];
        return (record.integrityCommitment, record.finalizedVersion, record.owner, record.registered);
    }

    function getCase(bytes32 caseRef)
        external
        view
        returns (
            bytes32 willRef,
            address lawyer,
            uint32 witnessCount,
            uint32 confirmedWitnessCount,
            bool approved,
            address[] memory witnesses
        )
    {
        CaseRecord storage record = cases[caseRef];
        return (
            record.willRef,
            record.lawyer,
            record.witnessCount,
            record.confirmedWitnessCount,
            record.approved,
            record.witnesses
        );
    }

    function getRelease(bytes32 caseRef, bytes32 beneficiaryRef)
        external
        view
        returns (bytes32 entryScopeHash, bool authorized, bool revoked)
    {
        ReleaseRecord memory record = releases[caseRef][beneficiaryRef];
        return (record.entryScopeHash, record.authorized, record.revoked);
    }

    function isReleaseAuthorized(bytes32 caseRef, bytes32 beneficiaryRef, bytes32 entryScopeHash)
        external
        view
        returns (bool)
    {
        ReleaseRecord memory record = releases[caseRef][beneficiaryRef];
        return record.authorized && !record.revoked && record.entryScopeHash == entryScopeHash;
    }

    function isWitnessConfirmed(bytes32 caseRef, address witness) external view returns (bool) {
        return confirmedWitnesses[caseRef][witness];
    }

    function domainSeparator() external view returns (bytes32) {
        return _domainSeparator();
    }

    function _revokeRelease(
        CaseRecord storage caseRecord,
        bytes32 caseRef,
        bytes32 beneficiaryRef,
        address actor,
        bool emergency,
        uint256 nonce,
        uint64 deadline,
        bytes memory signature
    ) private {
        ReleaseRecord storage releaseRecord = releases[caseRef][beneficiaryRef];
        if (!releaseRecord.authorized) revert ReleaseNotFound();
        if (releaseRecord.revoked) revert AlreadyRevoked();

        if (!emergency) {
            _checkNonce(actor, RELEASE_REVOCATION_ACTION, nonce, deadline);
            bytes32 structHash = keccak256(
                abi.encode(
                    RELEASE_REVOCATION_TYPEHASH,
                    caseRecord.willRef,
                    caseRef,
                    beneficiaryRef,
                    nonce,
                    deadline,
                    actor
                )
            );
            _requireValidSignature(actor, _hashTypedData(structHash), signature);
            _consumeNonce(actor, RELEASE_REVOCATION_ACTION);
        }
        releaseRecord.revoked = true;
        emit BeneficiaryReleaseRevoked(caseRecord.willRef, caseRef, beneficiaryRef, actor, emergency);
    }

    function _checkNonce(address signer, bytes32 action, uint256 nonce, uint64 deadline) private view {
        if (block.timestamp > deadline) revert ExpiredSignature();
        if (nonces[signer][action] != nonce) revert InvalidNonce();
    }

    function _consumeNonce(address signer, bytes32 action) private {
        nonces[signer][action] += 1;
    }

    function _requireValidSignature(address signer, bytes32 digest, bytes memory signature) private view {
        if (signer.code.length == 0) {
            if (_recover(digest, signature) != signer) revert InvalidSignature();
            return;
        }
        try IERC1271WorkflowWallet(signer).isValidSignature(digest, signature) returns (bytes4 magicValue) {
            if (magicValue != ERC1271_MAGIC_VALUE) revert InvalidSignature();
        } catch {
            revert InvalidSignature();
        }
    }

    function _recover(bytes32 digest, bytes memory signature) private pure returns (address recovered) {
        if (signature.length != 65) return address(0);
        bytes32 r;
        bytes32 s;
        uint8 v;
        assembly ("memory-safe") {
            r := mload(add(signature, 32))
            s := mload(add(signature, 64))
            v := byte(0, mload(add(signature, 96)))
        }
        if (uint256(s) > 0x7fffffffffffffffffffffffffffffff5d576e7357a4501ddfe92f46681b20a0) {
            return address(0);
        }
        if (v != 27 && v != 28) return address(0);
        recovered = ecrecover(digest, v, r, s);
    }

    function _hashTypedData(bytes32 structHash) private view returns (bytes32) {
        return keccak256(abi.encodePacked("\x19\x01", _domainSeparator(), structHash));
    }

    function _domainSeparator() private view returns (bytes32) {
        return keccak256(
            abi.encode(
                EIP712_DOMAIN_TYPEHASH,
                NAME_HASH,
                VERSION_HASH,
                block.chainid,
                address(this)
            )
        );
    }
}
