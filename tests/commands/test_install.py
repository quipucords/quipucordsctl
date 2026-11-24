"""Test the "install" command."""

import argparse
import logging
import pathlib
from unittest import mock

import pytest

from quipucordsctl import settings, shell_utils
from quipucordsctl.commands import install
from quipucordsctl.systemdunitparser import SystemdUnitParser


@pytest.fixture(autouse=True)
def not_root():
    """Pretend not to be root so tests behave the same for any test runner user."""
    with mock.patch.object(install.user_utils, "is_root", return_value=False):
        yield


@pytest.fixture
def mock_shell_utils():
    """Mock the entire shell_utils module to prevent external program execution."""
    with mock.patch.object(install, "shell_utils") as mock_shell_utils:
        yield mock_shell_utils


def test_get_help():
    """Test the get_help returns an appropriate string."""
    assert settings.SERVER_SOFTWARE_NAME in install.get_help()


def test_get_description():
    """Test the get_description returns an appropriate string."""
    assert "`install`" in install.get_description()


@pytest.mark.parametrize(
    "args,attr_name,expected",
    (
        (["--linger"], "linger", True),
        (["--no-linger"], "linger", False),
        ([], "linger", True),
        (["--start"], "start", True),
        (["--no-start"], "start", False),
        ([], "start", True),
    ),
)
def test_setup_parser(args, attr_name, expected):
    """Test the setup_parser configures parser as expected."""
    parser = argparse.ArgumentParser()
    install.setup_parser(parser)

    value = getattr(parser.parse_args(args), attr_name)
    if type(expected) is bool:
        assert value is expected
    else:
        assert value == expected


def test_install_run(
    temp_config_directories: dict[str, pathlib.Path], tmp_path: pathlib.Path, faker
):
    """
    Test the "install" command happy path.

    This test also includes two file overrides to ensure they are used correctly.
    """
    override_conf_dir = pathlib.Path(tmp_path / "override_conf_dir")
    override_conf_dir.mkdir(parents=True, exist_ok=False)

    # Define an override to exercise the path for systemd files.
    unit_override_section = "Unit"
    unit_override_key = "Description"
    unit_override_value = faker.sentence()
    with (override_conf_dir / "quipucords-app.container").open("w") as fp:
        fp.write(
            f"[{unit_override_section}]\n{unit_override_key}={unit_override_value}\n"
        )

    # Define an override to exercise the path for plain env files.
    env_override_key = "QUIPUCORDS_NETWORK_INSPECT_JOB_TIMEOUT"
    env_override_value = faker.pyint(min_value=100, max_value=1000)
    with (override_conf_dir / "env-server.env").open("w") as fp:
        fp.write(f"{env_override_key}={env_override_value}\n")

    mock_args = mock.Mock()
    mock_args.override_conf_dir = override_conf_dir
    data_dir = temp_config_directories["SERVER_DATA_DIR"]
    env_dir = temp_config_directories["SERVER_ENV_DIR"]
    systemd_dir = temp_config_directories["SYSTEMD_UNITS_DIR"]
    with (
        mock.patch.object(install, "podman_utils") as podman_utils,
        mock.patch.object(install, "systemctl_utils") as systemctl_utils,
        mock.patch.object(install, "reset_secrets") as reset_secrets,
        mock.patch.object(install, "systemctl_reload") as systemctl_reload,
        mock.patch.object(install, "loginctl_utils") as loginctl_utils,
        mock.patch.object(install, "user_utils") as user_utils,
    ):
        reset_secrets.return_value = True
        loginctl_utils.enable_linger.return_value = True
        systemctl_utils.start_service.return_value = True
        mock_args.start = True

        install.run(mock_args)

        user_utils.ensure_not_root.assert_called_once()
        podman_utils.ensure_podman_socket.assert_called_once()
        podman_utils.ensure_cgroups_v2.assert_called_once()
        systemctl_utils.ensure_systemd_user_session.assert_called_once()
        reset_secrets.assert_called_once_with(mock_args)
        systemctl_reload.assert_called_once()
        loginctl_utils.enable_linger.assert_called_once()
        systemctl_utils.start_service.assert_called_once()

        # Spot-check only a few paths that should now exist.
        assert (data_dir / "data").is_dir()
        assert (env_dir / "env-app.env").is_file()
        assert (systemd_dir / "quipucords-app.container").is_file()

        # Verify the env file override was read and written.
        matching_lines = [
            line
            for line in (env_dir / "env-server.env").read_text().splitlines()
            if line.startswith(f"{env_override_key}=")
        ]
        # Check the last matching line because we simply append to env files.
        assert matching_lines[-1] == f"{env_override_key}={env_override_value}"

        # Verify the systemd unit file override was read and written.
        parser = SystemdUnitParser()
        parser.read(str((systemd_dir / "quipucords-app.container")))
        assert parser[unit_override_section][unit_override_key] == unit_override_value


def test_install_run_rejects_root():
    """Test the "install" command refuses to run as root and does nothing else."""
    mock_args = mock.Mock()

    with (
        mock.patch.object(install, "podman_utils") as podman_utils,
        mock.patch.object(install, "systemctl_utils") as systemctl_utils,
        mock.patch.object(install, "reset_secrets") as reset_secrets,
        mock.patch.object(install.user_utils, "is_root", return_value=True),
        pytest.raises(install.user_utils.RunningAsRootError),
    ):
        install.run(mock_args)

    systemctl_utils.ensure_systemd_user_session.assert_not_called()
    podman_utils.ensure_podman_socket.assert_not_called()
    reset_secrets.assert_not_called()


def test_reset_secrets_happy_path(caplog):
    """Test the installer.reset_secrets helper function."""
    caplog.set_level(logging.ERROR)
    mock_args = mock.Mock()

    with mock.patch.object(
        install, "_RESET_SECRETS_MODULE_ERROR_MESSAGE"
    ) as module_error_mapping:
        mock_reset_module_a = mock.Mock()
        mock_reset_module_a.is_set.return_value = False
        mock_reset_module_a.run.return_value = True

        mock_reset_module_b = mock.Mock()
        mock_reset_module_b.is_set.return_value = False
        mock_reset_module_b.run.return_value = True

        module_error_mapping.items.return_value = [
            (mock_reset_module_a, mock.Mock()),
            (mock_reset_module_b, mock.Mock()),
        ]

        assert install.reset_secrets(mock_args)
        assert len(caplog.messages) == 0

        mock_reset_module_a.is_set.assert_called_once()
        mock_reset_module_a.run.assert_called_once_with(mock_args)
        mock_reset_module_b.is_set.assert_called_once()
        mock_reset_module_b.run.assert_called_once_with(mock_args)


def test_reset_secrets_failure(caplog):
    """Test installer.reset_secrets when a secret reset command fails."""
    caplog.set_level(logging.ERROR)
    mock_args = mock.Mock()

    with mock.patch.object(
        install, "_RESET_SECRETS_MODULE_ERROR_MESSAGE"
    ) as module_error_mapping:
        mock_reset_module = mock.Mock()
        error_message = "uh oh!"
        module_error_mapping.items.return_value = [(mock_reset_module, error_message)]
        mock_reset_module.is_set.return_value = False
        mock_reset_module.run.return_value = False  # this is the failure

        assert not install.reset_secrets(mock_args)
        assert error_message == caplog.messages[0]
        mock_reset_module.is_set.assert_called_once()
        mock_reset_module.run.assert_called_once_with(mock_args)


def test_systemctl_reload(mock_shell_utils):
    """Test systemctl_reload invokes expected shell commands."""
    install.systemctl_reload()
    mock_shell_utils.run_command.assert_has_calls(
        (
            mock.call(settings.SYSTEMCTL_USER_RESET_FAILED_CMD),
            mock.call(settings.SYSTEMCTL_USER_DAEMON_RELOAD_CMD),
        )
    )


def test_mkdirs_happy_path(temp_config_directories):
    """Test mkdirs creates directories as defined in the settings."""
    # Make at least one exist already to verify that's okay.
    assert not install.settings.SERVER_DATA_DIR.exists()
    install.settings.SERVER_DATA_DIR.mkdir(parents=True)
    install.mkdirs()
    assert install.settings.SERVER_ENV_DIR.is_dir()
    assert install.settings.SYSTEMD_UNITS_DIR.is_dir()
    assert len(install.settings.SERVER_DATA_SUBDIRS) > 0
    for subdir in install.settings.SERVER_DATA_SUBDIRS.values():
        assert subdir.is_dir()


def test_mkdirs_fails_because_expected_dir_is_a_file(temp_config_directories):
    """
    Test mkdirs fails if an expected path already exists and is not a directory.

    We do not have any special handling here. We just expect pathlib to raise OSError.
    """
    assert not install.settings.SERVER_DATA_DIR.exists()
    install.settings.SERVER_ENV_DIR.touch()
    assert not install.settings.SERVER_DATA_DIR.is_dir()
    with pytest.raises(OSError):
        install.mkdirs()


def test_update_systemd_template_config_with_overrides_missing_header(
    tmp_path: pathlib.Path, caplog
):
    """Test handling malformed systemd-style override file with no section headers."""
    caplog.set_level(logging.WARNING)

    template_filename = "quipucords-app.container"
    override_conf_path = pathlib.Path(tmp_path / template_filename)
    override_conf_path.write_text("Oops! This file has no section headers.")

    template_config = SystemdUnitParser()

    template_path = shell_utils.systemd_template_dir() / template_filename
    template_config = SystemdUnitParser()
    template_config.read(template_path)

    install._update_systemd_template_config_with_overrides(
        template_filename, template_config, override_conf_path
    )

    assert caplog.messages[0].startswith(f"Skipping overrides for {template_filename}")


def test_install_run_ensure_images_called(
    temp_config_directories: dict[str, pathlib.Path], tmp_path: pathlib.Path
):
    """Test that install calls ensure_images."""
    mock_args = mock.Mock()
    mock_args.override_conf_dir = None
    mock_args.start = True

    with (
        mock.patch.object(install, "podman_utils") as mock_podman_utils,
        mock.patch.object(install, "systemctl_utils") as mock_systemctl_utils,
        mock.patch.object(install, "reset_secrets", return_value=True),
        mock.patch.object(install, "systemctl_reload"),
        mock.patch.object(install, "loginctl_utils") as mock_loginctl_utils,
    ):
        mock_podman_utils.ensure_images.return_value = True
        mock_loginctl_utils.enable_linger.return_value = True
        mock_systemctl_utils.start_service.return_value = True

        result = install.run(mock_args)

        assert result is True
        mock_podman_utils.ensure_images.assert_called_once()


def test_install_run_fails_when_ensure_images_fails(
    temp_config_directories: dict[str, pathlib.Path], tmp_path: pathlib.Path
):
    """Test that install returns False when ensure_images fails."""
    mock_args = mock.Mock()
    mock_args.override_conf_dir = None
    mock_args.start = True

    with (
        mock.patch.object(install, "podman_utils") as mock_podman_utils,
        mock.patch.object(install, "systemctl_utils"),
        mock.patch.object(install, "reset_secrets", return_value=True),
        mock.patch.object(install, "systemctl_reload"),
        mock.patch.object(install, "loginctl_utils") as mock_loginctl_utils,
    ):
        mock_podman_utils.ensure_images.return_value = False  # Images failed
        mock_loginctl_utils.enable_linger.return_value = True

        result = install.run(mock_args)

        assert result is False
        mock_podman_utils.ensure_images.assert_called_once()
        mock_loginctl_utils.enable_linger.assert_not_called()


def test_install_run_with_no_start_skips_start_service(
    temp_config_directories: dict[str, pathlib.Path], tmp_path: pathlib.Path
):
    """Test that install with --no-start does not call start_service."""
    mock_args = mock.Mock()
    mock_args.override_conf_dir = None
    mock_args.start = False
    mock_args.quiet = False

    with (
        mock.patch.object(install, "podman_utils") as mock_podman_utils,
        mock.patch.object(install, "systemctl_utils") as mock_systemctl_utils,
        mock.patch.object(install, "reset_secrets", return_value=True),
        mock.patch.object(install, "systemctl_reload"),
        mock.patch.object(install, "loginctl_utils") as mock_loginctl_utils,
    ):
        mock_podman_utils.ensure_images.return_value = True
        mock_loginctl_utils.enable_linger.return_value = True

        result = install.run(mock_args)

        assert result is True
        mock_systemctl_utils.start_service.assert_not_called()


def test_resolve_override_conf_dir_nonexistent(tmp_path, caplog):
    """Test resolve_override_conf_dir returns None and warns for a non-existent dir."""
    caplog.set_level(logging.WARNING)
    nonexistent_dir = str(tmp_path / "does_not_exist")
    result = install.resolve_override_conf_dir(nonexistent_dir)
    assert result is None
    assert "does not exist" in caplog.text


def test_start_server_prints_message_on_quiet_false(capsys):
    """Test start_server prints success message when start succeeds."""
    mock_args = mock.Mock()
    mock_args.start = True
    mock_args.quiet = False

    with mock.patch.object(install, "systemctl_utils") as mock_systemctl_utils:
        mock_systemctl_utils.start_service.return_value = True
        result = install.start_server(mock_args)

    assert result is True
    captured = capsys.readouterr()
    assert settings.SERVER_SOFTWARE_NAME in captured.out


def test_install_run_fails_when_start_service_fails(
    temp_config_directories: dict[str, pathlib.Path], tmp_path: pathlib.Path
):
    """Test that install returns False when start_service fails."""
    mock_args = mock.Mock()
    mock_args.override_conf_dir = None
    mock_args.start = True

    with (
        mock.patch.object(install, "podman_utils") as mock_podman_utils,
        mock.patch.object(install, "systemctl_utils") as mock_systemctl_utils,
        mock.patch.object(install, "reset_secrets", return_value=True),
        mock.patch.object(install, "systemctl_reload"),
        mock.patch.object(install, "loginctl_utils") as mock_loginctl_utils,
    ):
        mock_podman_utils.ensure_images.return_value = True
        mock_loginctl_utils.enable_linger.return_value = True
        mock_systemctl_utils.start_service.return_value = False

        result = install.run(mock_args)

        assert result is False
        mock_systemctl_utils.start_service.assert_called_once()


@pytest.mark.parametrize(
    "os_release_info,expected",
    (
        ({"ID": "rhel", "VERSION": "8.10"}, True),
        ({"ID": "rhel", "VERSION": "8.0"}, True),
        ({"ID": "rhel", "VERSION": "80"}, False),
        ({"ID": "rhel", "VERSION": "9.4"}, False),
        ({"ID": "rhel", "VERSION": "10"}, False),
        ({"ID": "fedora", "VERSION": "41"}, False),
        ({"ID": "linux"}, False),  # default value for empty/unparseable release file
    ),
)
def test_is_rhel8(os_release_info, expected):
    """Test is_rhel8 correctly identifies RHEL 8."""
    with mock.patch("platform.freedesktop_os_release", return_value=os_release_info):
        assert install.is_rhel8() is expected


def test_is_rhel8_missing_file():
    """Test is_rhel8 returns False when os-release file does not exist."""
    with mock.patch("platform.freedesktop_os_release", side_effect=OSError):
        assert install.is_rhel8() is False


def test_warn_if_rhel8_logs_warning(caplog):
    """Test warn_if_rhel8 emits a warning on RHEL 8."""
    with (
        caplog.at_level(logging.WARNING),
        mock.patch.object(install, "is_rhel8", return_value=True),
    ):
        install.warn_if_rhel8()
    assert "deprecated" in caplog.text.lower()


def test_warn_if_rhel8_no_warning_on_non_rhel8(caplog):
    """Test warn_if_rhel8 emits no warning on non-RHEL-8 hosts."""
    with (
        caplog.at_level(logging.WARNING),
        mock.patch.object(install, "is_rhel8", return_value=False),
    ):
        install.warn_if_rhel8()
    assert "deprecated" not in caplog.text.lower()
