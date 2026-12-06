"""Carry a previously authorized local repair through exact publisher updates."""

import hashlib
from pathlib import PurePosixPath
from zipfile import ZipFile

from harness_state import assert_local_path

MAIL_PATCH = "eui-mail-sparse-senders-20261112"
MAIL_FILE = "EllesmereUIMinimap/EUI_Minimap_Layout.lua"
BEFORE = '''            local senders = GetLatestThreeSenders and { GetLatestThreeSenders() } or nil
            if senders and #senders > 0 then'''
AFTER = '''            local latestSenders = GetLatestThreeSenders and { GetLatestThreeSenders() } or {}
            local senders = {}
            for senderIndex = 1, 3 do
                local sender = latestSenders[senderIndex]
                if type(sender) == "string" and sender ~= "" then
                    senders[#senders + 1] = sender
                end
            end
            if #senders > 0 then'''


def repair(data):
    # Preserve the publisher's exact line endings (including existing CRCRLF).
    newline = b"\r\r\n" if b"\r\r\n" in data else b"\r\n" if b"\r\n" in data else b"\n"
    old, new = (value.encode().replace(b"\n", newline) for value in (BEFORE, AFTER))
    if data.count(old) != 1:
        raise ValueError("The authorized mail repair needs review against this publisher source.")
    return data.replace(old, new, 1)


def transform(data, patch):
    if patch.get("id") != MAIL_PATCH or patch.get("file") != MAIL_FILE:
        raise ValueError("Unknown local addon repair.")
    if hashlib.sha256(data).hexdigest() != patch["before_sha256"]:
        raise ValueError("Local repair source differs from the reviewed file.")
    result = repair(data)
    if hashlib.sha256(result).hexdigest() != patch["after_sha256"]:
        raise ValueError("Local repair result differs from its reviewed hash.")
    return result


def carry_forward(archive, patches):
    planned = []
    with ZipFile(archive) as bundle:
        for patch in patches:
            if patch.get("id") != MAIL_PATCH or patch.get("file") != MAIL_FILE:
                raise ValueError("An existing local addon repair needs review before updating.")
            matches = [name for name in bundle.namelist() if name == MAIL_FILE or name.endswith("/" + MAIL_FILE)]
            if len(matches) != 1:
                raise ValueError("The repaired source file is missing or ambiguous in the new release.")
            source = bundle.read(matches[0])
            result = repair(source)
            planned.append(patch | {"before_sha256": hashlib.sha256(source).hexdigest(),
                                    "after_sha256": hashlib.sha256(result).hexdigest()})
    return planned


def apply_patches(addons, patches):
    for patch in patches:
        path = addons.joinpath(*PurePosixPath(patch["file"]).parts)
        if not path.is_relative_to(addons):
            raise ValueError("Local repair escaped the selected addon folder.")
        assert_local_path(path)
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() == patch["after_sha256"]:
            continue
        path.write_bytes(transform(data, patch))


def patched_tree(bundle, wrapper, expected, patches):
    for patch in patches:
        folder, relative = patch["file"].split("/", 1)
        if relative not in expected.get(folder, {}):
            raise ValueError("Local repair is outside the selected archive tree.")
        source = bundle.read((wrapper + "/" if wrapper else "") + patch["file"])
        result = transform(source, patch)
        expected[folder][relative] = {"size": len(result), "sha256": hashlib.sha256(result).hexdigest()}
