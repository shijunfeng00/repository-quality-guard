# Bifrost build inputs

RQG builds 24 production crates and workspace-hack from [Bifrost](https://github.com/BrokkAi/bifrost) 0.15.2. The upstream commit is `75e40e74aae46ba90cc675dd95ee46f57ffab727` and its Git tree is `8f807b01a5fb3109bec95f07721b45073c18300b`. No upstream branch tip is used.

The [inventory](../../maintainer/development/BIFROST-OVERLAY.json) binds the local build inputs, the reconstructed tree and 44 reviewed file hashes. The internal snapshot `01277c6b61357f2196e1dfd4a7e36c8c4c14fbf1` identifies the historical fork before the reviewed overlay. It is not fetched. The final source tree is `8c54a854e041e594b3015ebe8c1ce05785618a84`.

Run `python runtime/rqggraph/crates/restore.py /absolute/new/graph` from the RQG root to prepare a standalone workspace manually. The installer does this in temporary storage. A second argument may name a local Git repository containing that exact upstream commit.

The installer reads upstream blobs without checking out the upstream repository. Each select.json entry maps an upstream path to its local path and a list of one-based start lines and deletion lengths. Ranges apply in reverse order. The local Cargo manifests and workspace-hack build script are independent inputs. Git verifies the intermediate tree before applying rqg.patch to its temporary index. The exporter checks the final tree before writing source. Regenerate and review both files together when updating the upstream pin.

See LICENSE.md, NOTICE.md and licenses/ for notices. The RQG adapter, lockfile, tests and the project-specific changes remain in the parent repository.
