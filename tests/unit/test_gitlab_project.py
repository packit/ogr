# Copyright Contributors to the Packit project.
# SPDX-License-Identifier: MIT

import logging

import pytest
from flexmock import flexmock
from gitlab.exceptions import GitlabGetError, GitlabListError

from ogr.exceptions import GitForgeInternalError
from ogr.services.gitlab import GitlabProject

OWNER = flexmock(id=1, username="owner", access_level=50)
MAINTAINER = flexmock(id=2, username="maintainer", access_level=40)
DEVELOPER = flexmock(id=3, username="developer", access_level=30)
REPORTER = flexmock(id=4, username="reporter", access_level=20)
MEMBERS = [OWNER, MAINTAINER, DEVELOPER, REPORTER]
DEVELOPERS_AND_ABOVE = {"owner", "maintainer", "developer"}

# Role-based rules, as returned by gitlab.com
NO_ONE = {"access_level": 0, "user_id": None, "group_id": None}
DEVELOPERS = {"access_level": 30, "user_id": None, "group_id": None}
MAINTAINERS = {"access_level": 40, "user_id": None, "group_id": None}
# Admin (self-managed instances only)
ADMINS = {"access_level": 60, "user_id": None, "group_id": None}

# Rules for specific users and groups (paid plans only) could not be observed
# on gitlab.com; the shape follows the API docs, where ‹access_level› is null.
USER_RULE = {"access_level": None, "user_id": 4, "group_id": None}
GROUP_RULE = {"access_level": None, "user_id": None, "group_id": 456}
NON_MEMBER_RULE = {"access_level": None, "user_id": 123, "group_id": None}
# Defensive: such rules must not grant anything by their ‹access_level›
USER_RULE_WITH_LEVEL = {"access_level": 40, "user_id": 4, "group_id": None}
# Only in ‹push_access_levels›, deploy keys are not users
DEPLOY_KEY_RULE = {"access_level": 40, "deploy_key_id": 7, "user_id": None}
DEVELOPER_USER_RULE = {"access_level": None, "user_id": 3, "group_id": None}
# Names of users and groups are free text
USER_RULE_NAMED_LIKE_A_LABEL = {**USER_RULE, "access_level_description": "Group"}
GROUP_RULE_NAMED_LIKE_A_LABEL = {
    **GROUP_RULE,
    "access_level_description": "Deploy key",
}
# The token cannot view the group or deploy key, so its ID is ‹null›
HIDDEN_GROUP_RULE = {
    "access_level": 40,
    "access_level_description": "Group",
    "user_id": None,
    "group_id": None,
}
HIDDEN_DEPLOY_KEY_RULE = {
    "access_level": 40,
    "access_level_description": "Deploy key",
    "deploy_key_id": None,
}
# Custom roles (GitLab Ultimate) are not supported
CUSTOM_ROLE_RULE = {"access_level": 30, "member_role_id": 9, "user_id": None}


def protected_branch(name, *merge_access_levels, push=(NO_ONE,)):
    return flexmock(
        name=name,
        merge_access_levels=list(merge_access_levels),
        push_access_levels=list(push),
    )


def make_group(group_id):
    return flexmock(
        full_path=f"group-{group_id}",
        members=flexmock(
            list=lambda **_: [
                flexmock(username=f"group-{group_id}-member", access_level=30),
                flexmock(username=f"group-{group_id}-reporter", access_level=20),
            ],
        ),
    )


def share(group_id, access_level=30):
    return {"group_id": group_id, "group_access_level": access_level}


DEFAULT_SHARES = (share(456),)


def make_project(
    protected_branches=None,
    list_error=None,
    default_branch="main",
    groups=None,
    shared_with_groups=DEFAULT_SHARES,
):
    protectedbranches = flexmock()
    if list_error:
        protectedbranches.should_receive("list").and_raise(list_error)
    else:
        protectedbranches.should_receive("list").with_args(get_all=True).and_return(
            protected_branches or [],
        )

    gitlab_repo = flexmock(
        attributes={
            "default_branch": default_branch,
            "shared_with_groups": list(shared_with_groups),
        },
        protectedbranches=protectedbranches,
        members_all=flexmock(list=lambda **_: MEMBERS),
    )
    gitlab_instance = flexmock(
        groups=groups or flexmock(get=make_group),
    )
    return GitlabProject(
        repo="repo",
        namespace="namespace",
        service=flexmock(gitlab_instance=gitlab_instance),
        gitlab_repo=gitlab_repo,
    )


@pytest.mark.parametrize(
    ("protected_branches", "expected"),
    [
        pytest.param([], DEVELOPERS_AND_ABOVE, id="unprotected"),
        pytest.param(
            [protected_branch("release-*", NO_ONE)],
            DEVELOPERS_AND_ABOVE,
            id="unprotected-non-matching-wildcard",
        ),
        pytest.param(
            [protected_branch("main", MAINTAINERS)],
            {"owner", "maintainer"},
            id="maintainers",
        ),
        pytest.param(
            [protected_branch("main", DEVELOPERS)],
            DEVELOPERS_AND_ABOVE,
            id="developers-and-maintainers",
        ),
        pytest.param([protected_branch("main", NO_ONE)], set(), id="no-one"),
        pytest.param(
            [protected_branch("main", NO_ONE, push=[MAINTAINERS])],
            {"owner", "maintainer"},
            id="no-one-merge-but-maintainers-push",
        ),
        pytest.param(
            [protected_branch("main", MAINTAINERS, push=[DEVELOPERS])],
            DEVELOPERS_AND_ABOVE,
            id="maintainers-merge-but-developers-push",
        ),
        pytest.param(
            [protected_branch("main", NO_ONE, push=[USER_RULE])],
            set(),
            id="specific-reporter-push",
        ),
        pytest.param(
            [protected_branch("main", NO_ONE, push=[DEVELOPER_USER_RULE])],
            {"developer"},
            id="specific-developer-push",
        ),
        pytest.param(
            [protected_branch("main", USER_RULE_NAMED_LIKE_A_LABEL)],
            {"reporter"},
            id="user-named-group",
        ),
        pytest.param(
            [protected_branch("main", GROUP_RULE_NAMED_LIKE_A_LABEL)],
            {"group-456-member"},
            id="group-named-deploy-key",
        ),
        pytest.param(
            [protected_branch("main", NO_ONE, push=[DEPLOY_KEY_RULE])],
            set(),
            id="deploy-key-push",
        ),
        pytest.param(
            [protected_branch("main", CUSTOM_ROLE_RULE)],
            set(),
            id="custom-role",
        ),
        pytest.param(
            [protected_branch("main", HIDDEN_GROUP_RULE)],
            set(),
            id="hidden-group",
        ),
        pytest.param(
            [protected_branch("main", NO_ONE, push=[HIDDEN_DEPLOY_KEY_RULE])],
            set(),
            id="hidden-deploy-key",
        ),
        pytest.param(
            [protected_branch("main", NON_MEMBER_RULE)],
            set(),
            id="user-who-is-not-a-member",
        ),
        pytest.param([protected_branch("main", ADMINS)], set(), id="admins-only"),
        pytest.param(
            [protected_branch("main", DEVELOPERS, MAINTAINERS)],
            DEVELOPERS_AND_ABOVE,
            id="multiple-roles",
        ),
        pytest.param(
            [protected_branch("mai*", MAINTAINERS)],
            {"owner", "maintainer"},
            id="wildcard-only",
        ),
        pytest.param(
            [protected_branch("main", NO_ONE), protected_branch("mai*", DEVELOPERS)],
            DEVELOPERS_AND_ABOVE,
            id="most-permissive-rule-wins",
        ),
        pytest.param(
            [protected_branch("main", USER_RULE)],
            {"reporter"},
            id="specific-user",
        ),
        pytest.param(
            [protected_branch("main", USER_RULE_WITH_LEVEL)],
            {"reporter"},
            id="specific-user-access-level-ignored",
        ),
        pytest.param(
            [protected_branch("main", GROUP_RULE)],
            {"group-456-member"},
            id="specific-group",
        ),
        pytest.param(
            [protected_branch("main", MAINTAINERS, USER_RULE)],
            {"owner", "maintainer", "reporter"},
            id="role-and-specific-user",
        ),
        pytest.param(
            [protected_branch("main", NO_ONE, USER_RULE, GROUP_RULE)],
            {"reporter", "group-456-member"},
            id="no-one-and-specific-user-and-group",
        ),
    ],
)
def test_who_can_merge_pr(protected_branches, expected):
    project = make_project(protected_branches)
    assert project.who_can_merge_pr() == expected


@pytest.mark.parametrize(
    "shared_with_groups",
    [
        pytest.param([], id="not-shared"),
        pytest.param([share(456, access_level=20)], id="shared-as-reporter"),
        pytest.param([share(789)], id="another-group-shared"),
    ],
)
def test_group_without_developer_access_to_project(shared_with_groups):
    project = make_project(
        [protected_branch("main", GROUP_RULE)],
        shared_with_groups=shared_with_groups,
    )

    assert project.who_can_merge_pr() == set()
    assert project.which_groups_can_merge_pr() == set()


def test_who_can_merge_pr_skips_inaccessible_group(caplog):
    groups = flexmock()
    groups.should_receive("get").and_raise(
        GitlabGetError(response_code=404, error_message="404 Group Not Found"),
    )
    project = make_project(
        [protected_branch("main", MAINTAINERS, GROUP_RULE)],
        groups=groups,
    )

    with caplog.at_level(logging.WARNING):
        assert project.who_can_merge_pr() == {"owner", "maintainer"}
    assert "Cannot get group 456" in caplog.text


def test_who_can_merge_pr_skips_unlistable_group_members(caplog):
    group = flexmock(full_path="group-456", members=flexmock())
    group.members.should_receive("list").and_raise(
        GitlabListError(response_code=403, error_message="403 Forbidden"),
    )
    project = make_project(
        [protected_branch("main", GROUP_RULE)],
        groups=flexmock(get=lambda _: group),
    )

    with caplog.at_level(logging.WARNING):
        assert project.who_can_merge_pr() == set()
    assert "Cannot list members of group 456" in caplog.text


@pytest.mark.parametrize("response_code", [403, 404])
def test_who_can_merge_pr_falls_back_when_protection_is_not_readable(
    response_code,
    caplog,
):
    # e.g. a token with Guest access to a private project gets 403
    project = make_project(
        list_error=GitlabListError(response_code=response_code, error_message="err"),
    )

    with caplog.at_level(logging.WARNING):
        users = project.who_can_merge_pr()

    assert users == DEVELOPERS_AND_ABOVE
    assert "Cannot read protected branches" in caplog.text


def test_who_can_merge_pr_does_not_fall_back_on_server_error():
    project = make_project(
        list_error=GitlabListError(response_code=502, error_message="Bad Gateway"),
    )

    with pytest.raises(GitForgeInternalError):
        project.who_can_merge_pr()


def test_who_can_merge_pr_without_default_branch():
    project = make_project([protected_branch("*", NO_ONE)], default_branch=None)
    assert project.who_can_merge_pr() == DEVELOPERS_AND_ABOVE


def test_can_merge_pr():
    project = make_project([protected_branch("main", MAINTAINERS)])
    assert project.can_merge_pr("maintainer")
    assert not project.can_merge_pr("developer")


@pytest.mark.parametrize(
    ("protected_branches", "expected"),
    [
        pytest.param([], set(), id="unprotected"),
        pytest.param([protected_branch("main", MAINTAINERS)], set(), id="roles-only"),
        pytest.param(
            [protected_branch("main", GROUP_RULE, USER_RULE)],
            {"group-456"},
            id="specific-group",
        ),
    ],
)
def test_which_groups_can_merge_pr(protected_branches, expected):
    project = make_project(protected_branches)
    assert project.which_groups_can_merge_pr() == expected


def test_which_groups_can_merge_pr_skips_inaccessible_group():
    groups = flexmock()
    groups.should_receive("get").and_raise(
        GitlabGetError(response_code=404, error_message="404 Group Not Found"),
    )
    project = make_project([protected_branch("main", GROUP_RULE)], groups=groups)

    assert project.which_groups_can_merge_pr() == set()


@pytest.mark.parametrize(
    ("pattern", "branch", "matches"),
    [
        ("main", "main", True),
        ("main", "main2", False),
        ("mai*", "main", True),
        ("*", "main", True),
        ("release/*", "release/1.0", True),
        ("*-stable", "main", False),
        ("release/*", "release/1.0/hotfix", True),
        ("*-stable", "1.0-stable", True),
        ("feature-*-done", "feature-x-done", True),
        ("feature-*-done", "feature-x-todo", False),
        ("Main", "main", False),
        # only ‹*› is special, other characters are literal
        ("ma.n", "main", False),
        ("ma?n", "main", False),
        ("v1.*", "v1.2", True),
        ("v1.*", "v122", False),
        ("[ab]*", "a", False),
    ],
)
def test_protected_branch_matches(pattern, branch, matches):
    assert GitlabProject._protected_branch_matches(pattern, branch) is matches


def failing_get(error):
    manager = flexmock()
    manager.should_receive("get").and_raise(error)
    return manager


def test_who_can_merge_pr_does_not_skip_group_on_server_error():
    error = GitlabGetError(response_code=502, error_message="Bad Gateway")
    project = make_project(
        [protected_branch("main", GROUP_RULE)],
        groups=failing_get(error),
    )

    with pytest.raises(GitForgeInternalError):
        project.who_can_merge_pr()


def test_who_can_merge_pr_with_dict_members():
    project = make_project([protected_branch("main", MAINTAINERS, USER_RULE)])
    project.gitlab_repo.members_all = flexmock(
        list=lambda **_: [
            {"id": m.id, "username": m.username, "access_level": m.access_level}
            for m in MEMBERS
        ],
    )

    assert project.who_can_merge_pr() == {"owner", "maintainer", "reporter"}
