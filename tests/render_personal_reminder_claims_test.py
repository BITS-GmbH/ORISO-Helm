"""The ordinary UserService upgrade retains legacy claims until the operator cuts over."""

from render_appointment_encryption_key_test import documents, render, userservice_env


def test_default_rollout_preserves_legacy_claims():
    env = userservice_env(documents(render()))
    assert env["PERSONAL_REMINDER_OPAQUE_CLAIMS_ENABLED"]["value"] == "false"
    assert "PERSONAL_REMINDER_HMAC_SECRET" not in env


def test_operator_can_pin_the_existing_key_before_cutover():
    env = userservice_env(documents(render(
        "userService.personalReminders.existingSecret.name=reminder-key",
    )))
    assert env["PERSONAL_REMINDER_OPAQUE_CLAIMS_ENABLED"]["value"] == "false"
    assert env["PERSONAL_REMINDER_HMAC_SECRET"]["valueFrom"]["secretKeyRef"] == {
        "name": "reminder-key", "key": "hmac-key",
    }


def test_opaque_claims_require_the_pinned_key():
    result = render("userService.personalReminders.opaqueClaims=true")
    assert result.returncode != 0
    assert "userService.personalReminders.existingSecret.name" in result.stderr
    env = userservice_env(documents(render(
        "userService.personalReminders.opaqueClaims=true",
        "userService.personalReminders.existingSecret.name=reminder-key",
        "userService.personalReminders.existingSecret.key=pinned",
    )))
    assert env["PERSONAL_REMINDER_OPAQUE_CLAIMS_ENABLED"]["value"] == "true"
    assert env["PERSONAL_REMINDER_HMAC_SECRET"]["valueFrom"]["secretKeyRef"] == {
        "name": "reminder-key", "key": "pinned",
    }


def test_invalid_mode_cannot_silently_restore_legacy_writes():
    result = render("userService.personalReminders.opaqueClaims=treu")
    assert result.returncode != 0
    assert "opaqueClaims must be true or false" in result.stderr


def test_only_first_encrypted_rollout_stops_the_old_readers():
    def deployment_spec(*args):
        return next(d["spec"] for d in documents(render(*args))
                    if d["kind"] == "Deployment" and d["metadata"]["name"] == "userservice")

    opaque = ("userService.personalReminders.opaqueClaims=true",
              "userService.personalReminders.existingSecret.name=reminder-key")
    encrypted = (*opaque, "userService.appointmentEncryption.enabled=true",
                 "userService.appointmentEncryption.existingSecret.name=appointment-key")
    rolling = {"type": "RollingUpdate", "rollingUpdate": {"maxSurge": 1, "maxUnavailable": 0}}
    premature = render("userService.appointmentEncryption.readersReady=true")
    assert premature.returncode != 0
    assert "readersReady" in premature.stderr
    assert deployment_spec()["strategy"] == rolling
    assert deployment_spec(*opaque)["strategy"] == rolling
    first = deployment_spec(*encrypted)
    steady = deployment_spec(*encrypted, "userService.appointmentEncryption.readersReady=true")
    assert first["strategy"] == {"type": "Recreate"}
    assert steady["strategy"] == rolling
    assert steady["template"] == first["template"]


def test_reference_must_be_independent_of_the_statistics_secret():
    result = render("userService.personalReminders.existingSecret.name=userservice-secret",
                    "userService.personalReminders.existingSecret.key=STATISTICS_MESSAGE_COUNT_HMAC_SECRET")
    assert result.returncode != 0
    assert "chart-owned" in result.stderr


def test_encryption_requires_completion_of_the_compatibility_rollout():
    result = render("userService.appointmentEncryption.enabled=true",
                    "userService.appointmentEncryption.existingSecret.name=appointment-key")
    assert result.returncode != 0
    assert "personalReminders.opaqueClaims" in result.stderr


if __name__ == "__main__":
    test_default_rollout_preserves_legacy_claims()
    test_operator_can_pin_the_existing_key_before_cutover()
    test_opaque_claims_require_the_pinned_key()
    test_encryption_requires_completion_of_the_compatibility_rollout()
    test_reference_must_be_independent_of_the_statistics_secret()
    test_invalid_mode_cannot_silently_restore_legacy_writes()
    test_only_first_encrypted_rollout_stops_the_old_readers()
