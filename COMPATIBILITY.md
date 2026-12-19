# Compatibility table for services

Methods/properties not listed in here are implemented for all services.
In case you find any error, please [create a new issue](https://github.com/packit/ogr/issues/new).

## Comments

### `IssueComment`

| | GitHub | GitLab | Pagure | Forgejo |
| ---------------- | :----: | :----: | :----: | :-----: |
| `body` (get/set) | ✔/✔ | ✔/✔ | ✔/✘ | ✔/✔ |
| `add_reaction` | ✔ | ✔ | ✘ | ✔ |
| `get_reactions` | ✔ | ✔ | ✘ | ✔ |

### `PRComment`

| | GitHub | GitLab | Pagure | Forgejo |
| ---------------- | :----: | :----: | :----: | :-----: |
| `body` (get/set) | ✔/✔ | ✔/✔ | ✔/✘ | ✔/✔ |
| `add_reaction` | ✔ | ✔ | ✘ | ✔ |
| `get_reactions` | ✔ | ✔ | ✘ | ✔ |

## Issue

| | GitHub | GitLab | Pagure | Forgejo |
| ----------- | :----: | :----: | :----: | :-----: |
| `add_label` | ✔ | ✔ | ✘ | ✔ |

## Pull request

| | GitHub | GitLab | Pagure | Forgejo |
| ----------------- | :----: | :----: | :----: | :-----: |
| `add_label` | ✔ | ✔ | ✘ | ✔ |
| `get_all_commits` | ✔ | ✔ | ✘ | ✔ |
| `closed_by` | ✘ | ✘ | ✔ | ✔ |
| `allow_maintainer_edit` | ✔ | ✔ | ✘ | ✔ |

## Release

| | GitHub | GitLab | Pagure | Forgejo |
| ----------------- | :----: | :----: | :----------------------: | :-----: |
| `edit_release` | ✔ | ✘ | ✘ | ✔ |
| `body` (only get) | ✔ | ✔ | ✘ (returns empty string) | ✔ |

## Commit flag

| | GitHub | GitLab | Pagure | Forgejo |
| -------- | :----: | :----: | :----: | :-----: |
| `edited` | ✔ | ✘ | ✔ | ✔ |

## Project

| | GitHub | GitLab | Pagure | Forgejo |
| ----------------------------- | :----: | :----: | :---------------------: | :-----: |
| `change_token` | ✘ | ✔ | ✔ | ✘ |
| `get_release` | ✔ | ✔ | ✘ | ✔ |
| `get_commits` | ✔ | ✔ | ✘ | ✔ |
| `get_latest_release` | ✔ | ✔ | ✘ | ✔ |
| `is_private` | ✔ | ✔ | ✘ (may not be accurate) | ✔ |
| `remove_user` | ✘ | ✘ | ✔ | ✔ |
| `add_group` | ✘ | ✘ | ✔ | ✘ |
| `remove_group` | ✘ | ✘ | ✔ | ✘ |
| `which_groups_can_merge_pr` | ✘ | ✔ | ✔ | ✘ |
| `get_pr_files_diff` | ✘ | ✘ | ✔ | ✘ |
| `get_users_with_given_access` | ✘ | ✘ | ✔ | ✔ |

On GitLab, `who_can_merge_pr`, `can_merge_pr` and `which_groups_can_merge_pr`
follow the branch protection of the default branch, both _Allowed to merge_ and
_Allowed to push and merge_ (users allowed to push can merge as well; pushing
also requires at least the Developer role). If the
token is not permitted to read it (observed on gitlab.com for tokens with only
Guest access to a private project), `who_can_merge_pr` falls back to members
with at least Developer access and `which_groups_can_merge_pr` returns an empty
set. Users and groups explicitly allowed to merge are available only on paid
GitLab plans; custom roles (GitLab Ultimate) are not supported.
`which_groups_can_merge_pr` returns only groups explicitly named in the branch
protection, not all groups the project is shared with. A named group counts only
if the project is shared with it with at least the Developer role. GitLab lists at most 100
protected branch rules, so rules beyond that are not taken into account.

## User

| | GitHub | GitLab | Pagure | Forgejo |
| -------------- | :----: | :----: | :----: | :-----: |
| `get_projects` | ✔ | ✘ | ✔ | ✔ |
| `get_forks` | ✔ | ✘ | ✔ | ✔ |
| `get_email` | ✔ | ✔ | ✘ | ✔ |

## Reaction

| | GitHub | GitLab | Pagure | Forgejo |
| -------- | :----: | :----: | :----: | :-----: |
| `delete` | ✔ | ✔ | ✘ | ✔ |

## Service

| | GitHub | GitLab | Pagure | Forgejo |
| ----------- | :----: | :----: | :----: | :-----: |
| `get_group` | ✘ | ✘ | ✔ | ✘ |
