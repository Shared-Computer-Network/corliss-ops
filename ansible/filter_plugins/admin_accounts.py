# The admins' accounts on an inference node (tasks/admin_accounts.yml, ADR-0015).
#
#   content | admins_list(key_types)       -> {user: [key line, ...]}, sorted, from
#                                            the admins.list host-config published
#   content | admin_keyfile                -> {'managed': bool, 'keys': [key line, ...]}
#                                            for one /etc/security/sudo_keys.d file
#   admins | admin_changes(keyfiles)       -> {'revoke': {user: [key line, ...]},
#                                              'dropped': {user: [key line, ...]}}
#
# admins_list refuses, rather than guesses at, anything but what host-config
# writes: a torn or truncated file must never read as "these admins were
# removed", so the trailer's count and sha256 must match the body. Names
# follow host-config's NAME_RE, and never root or ansible. A key line is
# "<type> <base64> [comment]" with no options, of a type the node's OpenSSH
# lists in `ssh -Q key`.
#
# The node's managed sudo key file is the record of which keys corliss-ops
# installed for a user (root-owned, so the user can't change it). So the keys
# to take out of authorized_keys are known from the node itself: all of a
# managed file's keys when its user is no longer listed (revoke), and the ones
# no longer listed for a user who is (dropped, a rotated key). An unmanaged
# file, made by hand, is never acted on. Nor is a login key that was never in
# a managed file (one from before the node was managed): admin_extra_keys
# only reports it.

import hashlib
import re

from ansible.errors import AnsibleFilterError

NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
RESERVED = {"root", "ansible"}
BLOB_RE = re.compile(r"^[A-Za-z0-9+/]+=*$")
TRAILER_RE = re.compile(r"^# end (\d+) ([0-9a-f]{64})$")
MARKER = "# Managed by corliss-ops (tasks/admin_accounts.yml)"


def _key_line(text, key_types, where):
    parts = text.split(None, 2)
    if len(parts) < 2:
        raise AnsibleFilterError("%s: not a public key line" % where)
    ktype, blob = parts[0], parts[1]
    comment = parts[2].strip() if len(parts) == 3 else ""
    if key_types is not None and ktype not in key_types:
        raise AnsibleFilterError(
            "%s: '%s' is not a key type this node's OpenSSH accepts (ssh -Q key)" % (where, ktype))
    if not BLOB_RE.match(blob):
        raise AnsibleFilterError("%s: the key's body is not base64" % where)
    if comment and not comment.isprintable():
        raise AnsibleFilterError("%s: the key's comment has control characters" % where)
    return ktype + " " + blob + (" " + comment if comment else "")


def blob(line):
    return line.split()[1]


def admins_list(content, key_types):
    key_types = set(key_types)
    lines = content.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if not lines or not TRAILER_RE.match(lines[-1]):
        raise AnsibleFilterError(
            "admins.list has no '# end <count> <sha256>' trailer: it is incomplete. "
            "Publish again on the host: host-config nonint publish-admins")
    count, digest = TRAILER_RE.match(lines[-1]).groups()
    body = [x for x in lines[:-1] if not x.startswith("#")]
    if any(x.startswith("# end ") for x in lines[:-1]):
        raise AnsibleFilterError("admins.list has more than one trailer")
    if hashlib.sha256("".join(x + "\n" for x in body).encode()).hexdigest() != digest \
            or len(body) != int(count):
        raise AnsibleFilterError(
            "admins.list does not match its trailer (count or sha256): it was cut short or "
            "changed. Publish again on the host: host-config nonint publish-admins")
    if not body:
        raise AnsibleFilterError("admins.list names no admins; refusing to revoke everyone")
    admins = {}
    for n, text in enumerate(body, 1):
        parts = text.split(None, 1)
        user = parts[0]
        where = "admins.list line %d (%s)" % (n, user)
        if not NAME_RE.match(user) or user in RESERVED:
            raise AnsibleFilterError("%s: not an admin account name" % where)
        if len(parts) < 2:
            raise AnsibleFilterError("%s: no key" % where)
        line = _key_line(parts[1], key_types, where)
        keys = admins.setdefault(user, [])
        if blob(line) not in [blob(k) for k in keys]:
            keys.append(line)
    return dict(sorted(admins.items()))


def admin_keyfile(content):
    lines = content.splitlines()
    managed = bool(lines) and lines[0].startswith(MARKER)
    keys = []
    for text in lines:
        if not text.strip() or text.lstrip().startswith("#"):
            continue
        try:
            keys.append(_key_line(text, None, "sudo key file"))
        except AnsibleFilterError:
            continue
    return {"managed": managed, "keys": keys}


def admin_changes(admins, keyfiles):
    revoke, dropped = {}, {}
    for user, info in sorted((keyfiles or {}).items()):
        if not info.get("managed"):
            continue
        if user not in admins:
            revoke[user] = list(info["keys"])
            continue
        listed = {blob(k) for k in admins[user]}
        gone = [k for k in info["keys"] if blob(k) not in listed]
        if gone:
            dropped[user] = gone
    return {"revoke": revoke, "dropped": dropped}


# getent's facts: passwd[user] = [x, uid, gid, gecos, home, shell];
# shadow[user] = [hash, ...].

def _usable_password(field):
    # '' counts: common-auth's nullok accepts an empty password. '*' (none)
    # and '!...' (locked) do not.
    return not (field or "").startswith(("*", "!"))


def admin_has_password(shadow):
    """The accounts a password unlocks; for them, PAM's fall-through to
    common-auth means password sudo if they are in the sudo group."""
    return sorted(u for u, v in (shadow or {}).items() if _usable_password((v or [""])[0]))


def admin_problems(admins, passwd, shadow):
    """Why an existing account can't be adopted as an admin; [] if all can."""
    problems = []
    for user in admins:
        if user not in passwd:
            continue
        uid = int(passwd[user][1])
        if uid < 1000:
            problems.append("%s is a system account (uid %d)" % (user, uid))
        elif _usable_password((shadow.get(user) or [""])[0]):
            problems.append("%s already exists with a password, which would give it password sudo" % user)
    return problems


def admin_ssh_paths(admins, passwd):
    """Each existing admin's ~/.ssh and authorized_keys, to check for symlinks."""
    paths = []
    for user in admins:
        if user in passwd:
            home = passwd[user][4].rstrip("/")
            paths += [home + "/.ssh", home + "/.ssh/authorized_keys"]
    return paths


def admin_unmanaged(sudo_members, keyfiles, admins, revoked, with_password, keys_dir):
    """What the node has that corliss-ops didn't make, for the report."""
    out = []
    for user in sorted(set(sudo_members) - set(admins) - set(revoked)):
        out.append("%s (sudo group%s)" % (
            user, ", HAS A PASSWORD: password sudo" if user in with_password else ""))
    for name, info in sorted((keyfiles or {}).items()):
        if not info.get("managed") and name not in admins:
            out.append("%s/%s (not managed)" % (keys_dir, name))
    return out


def admin_extra_keys(results, expected):
    """Login keys an admin has that host-config didn't publish for them: a key
    from before the node was managed, or one they added themselves. Reported,
    never removed: the node has no record that corliss-ops installed them.
    results are `ssh-keygen -lf authorized_keys` per admin (item.key = user);
    expected is {user: [fingerprint, ...]}."""
    out = []
    for r in results or []:
        if r.get("skipped") or r.get("rc") != 0:
            continue
        user = r["item"]["key"]
        want = set((expected or {}).get(user, []))
        for line in r.get("stdout_lines", []):
            parts = line.split(None, 2)
            if len(parts) >= 2 and parts[1] not in want:
                out.append("%s %s" % (user, " ".join(parts[1:])))
    return out


def shared_keys_uncovered(shared_content, peruser_contents):
    """The keys in a shared /etc/security/sudo_keys that are in no per-user
    sudo_keys.d file: retiring the shared file would take their sudo away
    (tasks/sudo_by_key.yml, node-config nonint drop-shared)."""
    covered = set()
    for content in peruser_contents or []:
        covered.update(blob(k) for k in admin_keyfile(content)["keys"])
    return [k for k in admin_keyfile(shared_content or "")["keys"] if blob(k) not in covered]


class FilterModule(object):
    def filters(self):
        return {
            "admins_list": admins_list,
            "admin_keyfile": admin_keyfile,
            "admin_changes": admin_changes,
            "admin_has_password": admin_has_password,
            "admin_problems": admin_problems,
            "admin_ssh_paths": admin_ssh_paths,
            "admin_unmanaged": admin_unmanaged,
            "admin_extra_keys": admin_extra_keys,
            "shared_keys_uncovered": shared_keys_uncovered,
        }
