from rest_framework import serializers


class WorkflowSignatureSubmissionSerializer(serializers.Serializer):
    signature = serializers.RegexField(r'^0x[0-9a-fA-F]+$')
    nonce = serializers.IntegerField(min_value=0)
    deadline = serializers.IntegerField(min_value=1)


class BeneficiaryReleasePreparationSerializer(serializers.Serializer):
    beneficiary_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        allow_empty=False,
        max_length=100,
    )

    def validate_beneficiary_ids(self, value):
        if len(value) != len(set(value)):
            raise serializers.ValidationError('Provide unique beneficiary IDs.')
        return value


class WorkflowPauseSerializer(serializers.Serializer):
    paused = serializers.BooleanField()
