from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import phonenumbers
from django.contrib.auth.password_validation import validate_password
from rest_framework import serializers

from apps.accounts.models import User
from apps.accounts.services import next_expected_salary_date


class UserSerializer(serializers.ModelSerializer):
    email_verified = serializers.BooleanField(source="is_email_verified", read_only=True)
    profile_complete = serializers.BooleanField(read_only=True)
    next_expected_salary_date = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = [
            "id",
            "email",
            "first_name",
            "last_name",
            "role",
            "email_verified",
            "profile_complete",
            "country",
            "phone",
            "timezone",
            "expected_salary_day",
            "next_expected_salary_date",
            "created_at",
        ]
        read_only_fields = fields

    def get_next_expected_salary_date(self, obj) -> str | None:
        d = next_expected_salary_date(obj.expected_salary_day)
        return d.isoformat() if d else None


class RegisterSerializer(serializers.Serializer):
    first_name = serializers.CharField(max_length=100)
    last_name = serializers.CharField(max_length=100)
    email = serializers.EmailField()
    password = serializers.CharField(write_only=True, min_length=8)
    confirm_password = serializers.CharField(write_only=True)

    def validate(self, attrs):
        if attrs["password"] != attrs["confirm_password"]:
            raise serializers.ValidationError({"confirm_password": "Passwords do not match."})
        validate_password(attrs["password"])
        return attrs


class VerifyEmailSerializer(serializers.Serializer):
    token = serializers.CharField()


class EmailOnlySerializer(serializers.Serializer):
    email = serializers.EmailField()


class LoginSerializer(serializers.Serializer):
    email = serializers.EmailField()
    password = serializers.CharField(write_only=True)


class LogoutSerializer(serializers.Serializer):
    refresh = serializers.CharField()


class PasswordResetSerializer(serializers.Serializer):
    token = serializers.CharField()
    password = serializers.CharField(write_only=True, min_length=8)
    confirm_password = serializers.CharField(write_only=True)

    def validate(self, attrs):
        if attrs["password"] != attrs["confirm_password"]:
            raise serializers.ValidationError({"confirm_password": "Passwords do not match."})
        validate_password(attrs["password"])
        return attrs


class ChangePasswordSerializer(serializers.Serializer):
    current_password = serializers.CharField(write_only=True)
    new_password = serializers.CharField(write_only=True, min_length=8)
    confirm_password = serializers.CharField(write_only=True)

    def validate(self, attrs):
        if attrs["new_password"] != attrs["confirm_password"]:
            raise serializers.ValidationError({"confirm_password": "Passwords do not match."})
        validate_password(attrs["new_password"])
        return attrs


class UpdateMeSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ["first_name", "last_name", "timezone"]

    def validate_timezone(self, value):
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise serializers.ValidationError("Invalid IANA timezone.") from exc
        return value


class ProfileSetupSerializer(serializers.Serializer):
    country = serializers.CharField(min_length=2, max_length=2)
    phone = serializers.CharField(max_length=25)

    def validate(self, attrs):
        country = attrs["country"].upper()
        try:
            parsed = phonenumbers.parse(attrs["phone"], country)
        except phonenumbers.NumberParseException as exc:
            raise serializers.ValidationError({"phone": "Invalid phone number format."}) from exc
        if not phonenumbers.is_valid_number_for_region(parsed, country):
            raise serializers.ValidationError({"phone": f"Phone number is not valid for country {country}."})
        attrs["country"] = country
        attrs["phone"] = phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)
        return attrs


class ExpectedSalaryDateSerializer(serializers.Serializer):
    expected_salary_day = serializers.IntegerField(min_value=1, max_value=31)


class CloseAccountSerializer(serializers.Serializer):
    password = serializers.CharField(write_only=True)
