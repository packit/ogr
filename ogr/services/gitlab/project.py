# Copyright Contributors to the Packit project.
# SPDX-License-Identifier: MIT

import logging
import os
import re
from typing import Any, Optional, Union

import gitlab
from gitlab.exceptions import GitlabGetError, GitlabListError
from gitlab.v4.objects import Group, ProjectCommit
from gitlab.v4.objects import Project as GitlabObjectsProject

from ogr.abstract import (
    AccessLevel,
    CommitComment,
    CommitFlag,
    CommitStatus,
    GitTag,
    Issue,
    IssueStatus,
    PRStatus,
    PullRequest,
    Release,
)
from ogr.exceptions import GitlabAPIException, OperationNotSupported
from ogr.services import gitlab as ogr_gitlab
from ogr.services.base import BaseGitProject
from ogr.services.gitlab.comments import GitlabCommitComment
from ogr.services.gitlab.flag import GitlabCommitFlag
from ogr.services.gitlab.issue import GitlabIssue
from ogr.services.gitlab.pull_request import GitlabPullRequest
from ogr.services.gitlab.release import GitlabRelease
from ogr.utils import filter_paths, indirect

logger = logging.getLogger(__name__)


class GitlabProject(BaseGitProject):
    service: "ogr_gitlab.GitlabService"

    def __init__(
        self,
        repo: str,
        service: "ogr_gitlab.GitlabService",
        namespace: str,
        gitlab_repo=None,
        **unprocess_kwargs,
    ) -> None:
        if unprocess_kwargs:
            logger.warning(
                f"GitlabProject will not process these kwargs: {unprocess_kwargs}",
            )
        super().__init__(repo, service, namespace)
        self._gitlab_repo = gitlab_repo
        self.read_only = False

    @property
    def gitlab_repo(self) -> GitlabObjectsProject:
        if not self._gitlab_repo:
            self._gitlab_repo = self.service.gitlab_instance.projects.get(
                f"{self.namespace}/{self.repo}",
            )
        return self._gitlab_repo

    @property
    def is_fork(self) -> bool:
        return bool("forked_from_project" in self.gitlab_repo.attributes)

    @property
    def parent(self) -> Optional["GitlabProject"]:
        if self.is_fork:
            parent_dict = self.gitlab_repo.attributes["forked_from_project"]
            return GitlabProject(
                repo=parent_dict["path"],
                service=self.service,
                namespace=parent_dict["namespace"]["full_path"],
            )
        return None

    @property
    def default_branch(self) -> Optional[str]:
        return self.gitlab_repo.attributes.get("default_branch")

    def __str__(self) -> str:
        # [FIXME] should include instance URL too…
        return f'GitlabProject(namespace="{self.namespace}", repo="{self.repo}")'

    def __eq__(self, o: object) -> bool:
        if not isinstance(o, GitlabProject):
            return False

        return (
            self.repo == o.repo
            and self.namespace == o.namespace
            and self.service == o.service
        )

    @property
    def has_issues(self) -> bool:
        return self.gitlab_repo.issues_enabled

    def _construct_fork_project(self) -> Optional["GitlabProject"]:
        user_login = self.service.user.get_username()
        try:
            project = GitlabProject(
                repo=self.repo,
                service=self.service,
                namespace=user_login,
            )
            if project.gitlab_repo:
                return project
        except Exception as ex:
            logger.debug(f"Project {user_login}/{self.repo} does not exist: {ex}")
        return None

    def exists(self) -> bool:
        try:
            _ = self.gitlab_repo
            return True
        except gitlab.exceptions.GitlabGetError as ex:
            if "404 Project Not Found" in str(ex):
                return False
            raise GitlabAPIException from ex

    def is_private(self) -> bool:
        return self.gitlab_repo.attributes["visibility"] == "private"

    def is_forked(self) -> bool:
        return bool(self._construct_fork_project())

    def get_description(self) -> str:
        return self.gitlab_repo.attributes["description"]

    @property
    def description(self) -> str:
        return self.gitlab_repo.attributes["description"]

    @description.setter
    def description(self, new_description: str) -> None:
        self.gitlab_repo.description = new_description
        self.gitlab_repo.save()

    def get_fork(self, create: bool = True) -> Optional["GitlabProject"]:
        # The cheapest check that assumes fork has the same repository name as
        # the upstream
        if fork := self._construct_fork_project():
            return fork

        # If not successful, the fork could still exist, but has a custom name
        username = self.service.user.get_username()
        for fork in self.get_forks():
            if fork.gitlab_repo.namespace["full_path"] == username:
                return fork

        # We have not found any fork owned by the auth'd user
        if create:
            return self.fork_create()

        logger.info(
            f"Fork of {self.gitlab_repo.attributes['name']}"
            " does not exist and we were asked not to create it.",
        )
        return None

    def get_owners(self) -> list[str]:
        return self._get_collaborators_with_given_access(
            access_levels=[gitlab.const.OWNER_ACCESS],
        )

    def who_can_close_issue(self) -> set[str]:
        return set(
            self._get_collaborators_with_given_access(
                access_levels=[
                    gitlab.const.REPORTER_ACCESS,
                    gitlab.const.DEVELOPER_ACCESS,
                    gitlab.const.MAINTAINER_ACCESS,
                    gitlab.const.OWNER_ACCESS,
                ],
            ),
        )

    @staticmethod
    def _protected_branch_matches(pattern: str, branch: str) -> bool:
        """
        Check whether a protected branch rule applies to the given branch.

        GitLab supports only the `*` wildcard in protected branch names and it
        matches any sequence of characters, including `/`.
        """
        regex = ".*".join(re.escape(part) for part in pattern.split("*"))
        return re.fullmatch(regex, branch) is not None

    @staticmethod
    def _is_permission_error(ex: Union[GitlabGetError, GitlabListError]) -> bool:
        """
        Check whether the error was caused by the token not being permitted
        to read the resource, as opposed to e.g. GitLab being unavailable.
        """
        return ex.response_code in (403, 404)

    def _get_merge_rules(self, branch: Optional[str]) -> Optional[list[dict]]:
        """
        Get the protected branch rules that allow merging into the given branch.

        Both ‹Allowed to merge› and ‹Allowed to push and merge› rules are
        returned, because users allowed to push can merge too, even if they
        are not allowed to merge explicitly.

        All protected branch rules are listed and matched against the branch,
        because a branch protected only by a wildcard rule (e.g. `release-*`)
        cannot be fetched by its own name.

        Args:
            branch: Name of the branch.

        Returns:
            Access levels of all matching rules, those from ‹Allowed to push
            and merge› marked with `is_push_rule`, or `None` if the branch is not
            protected or the protection cannot be read due to insufficient
            permissions (e.g. the token has only Guest access to a private
            project). In both cases the default, role-based permissions apply.

        Raises:
            GitlabListError: For errors other than insufficient permissions,
                e.g. when GitLab is unavailable, so that a transient failure
                does not silently change the permissions.
        """
        if not branch:
            logger.debug(f"{self} has no default branch, using role-based permissions")
            return None

        try:
            protected_branches = self.gitlab_repo.protectedbranches.list(get_all=True)
        except GitlabListError as ex:
            if not self._is_permission_error(ex):
                raise
            logger.warning(
                f"Cannot read protected branches of {self}, falling back to "
                f"role-based permissions: {ex}",
            )
            return None

        matching = [
            protected_branch
            for protected_branch in protected_branches
            if self._protected_branch_matches(protected_branch.name, branch)
        ]
        if not matching:
            return None

        # GitLab applies the most permissive rule when multiple rules match
        # the same branch, therefore we can join the allowed levels together.
        return [
            {**access_level, "is_push_rule": is_push_rule}
            for protected_branch in matching
            for is_push_rule, access_levels in (
                (False, protected_branch.merge_access_levels),
                (True, protected_branch.push_access_levels),
            )
            for access_level in access_levels
        ]

    def who_can_merge_pr(self) -> set[str]:
        """
        Only the protection of the default branch is considered.

        Returns:
            Usernames of all users who are allowed to merge into the default
            branch, as configured in its branch protection. If the default
            branch is not protected or its protection cannot be read, project
            members with at least Developer access are returned.
        """
        rules = self._get_merge_rules(self.default_branch)
        if rules is None:
            # Without branch protection, Developers and above can merge.
            rules = [{"access_level": gitlab.const.DEVELOPER_ACCESS}]

        members = self._get_project_members()
        users: set[str] = set()
        allowed_roles: list[int] = []
        for rule in rules:
            # Check other kinds of rules first, as they may also carry an
            # ‹access_level› (‹null› for users and groups according to the
            # API docs) that must not be interpreted as a role.
            if rule.get("deploy_key_id") or rule.get("member_role_id"):
                # Deploy keys are not users and custom roles (GitLab Ultimate)
                # are not supported.
                continue
            if user_id := rule.get("user_id"):
                # Only project members can merge, even when named in a rule,
                # and pushing also requires at least the Developer role.
                minimal_level = (
                    gitlab.const.DEVELOPER_ACCESS if rule.get("is_push_rule") else 0
                )
                users.update(
                    username
                    for member_id, username, access_level in members
                    if member_id == user_id and access_level >= minimal_level
                )
            elif rule.get("group_id"):
                users.update(self._get_group_member_usernames(rule["group_id"]))
            elif rule.get("access_level_description") in ("Group", "Deploy key"):
                # The ID of a group or deploy key that the token cannot view
                # is ‹null› and only this generic label tells it apart from
                # a role. Checked after the IDs, as users and groups can have
                # these names too.
                continue
            elif rule.get("access_level") in (
                gitlab.const.DEVELOPER_ACCESS,
                gitlab.const.MAINTAINER_ACCESS,
            ):
                # ‹No one› (0) and ‹Admin› (60) do not grant merge to members.
                allowed_roles.append(rule["access_level"])

        if allowed_roles:
            lowest_role = min(allowed_roles)
            users.update(
                username
                for _, username, access_level in members
                if lowest_role <= access_level <= gitlab.const.OWNER_ACCESS
            )

        return users

    def _group_can_be_allowed_to_merge(self, group_id: int) -> bool:
        """
        A group named in a protected branch rule is effective only if the
        project is shared with it with at least the Developer role. Ownership
        of the project by the group or its parent is not enough.
        """
        return any(
            share["group_id"] == group_id
            and share["group_access_level"] >= gitlab.const.DEVELOPER_ACCESS
            for share in self.gitlab_repo.attributes.get("shared_with_groups", [])
        )

    def _get_group(self, group_id: int) -> Optional[Group]:
        """
        Get a group allowed to merge by a protected branch rule.

        Returns:
            The group, or `None` if it cannot be read by the token.
        """
        try:
            return self.service.gitlab_instance.groups.get(group_id)
        except GitlabGetError as ex:
            if not self._is_permission_error(ex):
                raise
            logger.warning(f"Cannot get group {group_id} allowed to merge: {ex}")
            return None

    def _get_group_member_usernames(self, group_id: int) -> set[str]:
        """
        Get usernames of members of a group allowed to merge by a protected
        branch rule. Only direct members of the group with at least the
        Developer role in it are allowed to merge, members inherited from
        parent groups are not.

        Returns:
            Usernames, empty if the group or its members cannot be read by
            the token.
        """
        if not self._group_can_be_allowed_to_merge(group_id):
            return set()

        group = self._get_group(group_id)
        if not group:
            return set()

        try:
            return {
                member.username
                for member in group.members.list(get_all=True)
                if member.access_level >= gitlab.const.DEVELOPER_ACCESS
            }
        except GitlabListError as ex:
            if not self._is_permission_error(ex):
                raise
            logger.warning(f"Cannot list members of group {group_id}: {ex}")
            return set()

    def which_groups_can_merge_pr(self) -> set[str]:
        """
        Only groups explicitly named in the protection of the default branch
        are returned (available only on paid GitLab plans), not all groups
        the project is shared with. A named group is returned only if the
        project is shared with it with at least the Developer role.

        Returns:
            Full paths of groups that are explicitly allowed to merge into the
            default branch. Empty if there are no such rules or the protection
            cannot be read.
        """
        rules = self._get_merge_rules(self.default_branch)
        groups = (
            self._get_group(rule["group_id"])
            for rule in rules or []
            if rule.get("group_id")
            and self._group_can_be_allowed_to_merge(rule["group_id"])
        )
        return {group.full_path for group in groups if group}

    def can_merge_pr(self, username) -> bool:
        return username in self.who_can_merge_pr()

    def delete(self) -> None:
        self.gitlab_repo.delete()

    def _get_collaborators_with_given_access(
        self,
        access_levels: list[int],
    ) -> list[str]:
        """
        Get all project collaborators with one of the given access levels.
        Access levels:
            10 => Guest access
            20 => Reporter access
            30 => Developer access
            40 => Maintainer access
            50 => Owner access

        Returns:
            List of usernames.
        """
        return [
            username
            for _, username, access_level in self._get_project_members()
            if access_level in access_levels
        ]

    def _get_project_members(self) -> list[tuple[int, str, int]]:
        """
        Get all project members, including the inherited ones.

        Returns:
            List of tuples `(user ID, username, access level)`.
        """
        # TODO: Remove once ‹members_all› is available for all releases of ogr
        all_members = None
        if hasattr(self.gitlab_repo, "members_all"):
            all_members = self.gitlab_repo.members_all.list(all=True)
        else:
            all_members = self.gitlab_repo.members.all(all=True)

        response = []
        for member in all_members:
            if isinstance(member, dict):
                response.append(
                    (member["id"], member["username"], member["access_level"]),
                )
            else:
                response.append((member.id, member.username, member.access_level))
        return response

    def add_user(self, user: str, access_level: AccessLevel) -> None:
        access_dict = {
            AccessLevel.pull: gitlab.const.GUEST_ACCESS,
            AccessLevel.triage: gitlab.const.REPORTER_ACCESS,
            AccessLevel.push: gitlab.const.DEVELOPER_ACCESS,
            AccessLevel.admin: gitlab.const.MAINTAINER_ACCESS,
            AccessLevel.maintain: gitlab.const.OWNER_ACCESS,
        }
        try:
            user_id = self.service.gitlab_instance.users.list(username=user)[0].id
        except Exception as e:
            raise GitlabAPIException(f"User {user} not found") from e
        try:
            self.gitlab_repo.members.create(
                {"user_id": user_id, "access_level": access_dict[access_level]},
            )
        except Exception as e:
            raise GitlabAPIException(f"User {user} already exists") from e

    def request_access(self) -> None:
        try:
            self.gitlab_repo.accessrequests.create({})
        except gitlab.exceptions.GitlabCreateError as e:
            raise GitlabAPIException("Unable to request access") from e

    @indirect(GitlabPullRequest.get_list)
    def get_pr_list(self, status: PRStatus = PRStatus.open) -> list["PullRequest"]:
        pass

    def get_sha_from_tag(self, tag_name: str) -> str:
        try:
            tag = self.gitlab_repo.tags.get(tag_name)
            return tag.attributes["commit"]["id"]
        except gitlab.exceptions.GitlabGetError as ex:
            logger.error(f"Tag {tag_name} was not found.")
            raise GitlabAPIException(f"Tag {tag_name} was not found.") from ex

    @indirect(GitlabPullRequest.create)
    def create_pr(
        self,
        title: str,
        body: str,
        target_branch: str,
        source_branch: str,
        fork_username: Optional[str] = None,
        allow_maintainer_edit: Optional[bool] = None,
    ) -> "PullRequest":
        pass

    def commit_comment(
        self,
        commit: str,
        body: str,
        filename: Optional[str] = None,
        row: Optional[int] = None,
    ) -> "CommitComment":
        try:
            commit_object: ProjectCommit = self.gitlab_repo.commits.get(commit)
        except gitlab.exceptions.GitlabGetError as ex:
            logger.error(f"Commit {commit} was not found.")
            raise GitlabAPIException(f"Commit {commit} was not found.") from ex

        if filename and row:
            raw_comment = commit_object.comments.create(
                {"note": body, "path": filename, "line": row, "line_type": "new"},
            )
        else:
            raw_comment = commit_object.comments.create({"note": body})
        return self._commit_comment_from_gitlab_object(raw_comment, commit)

    @staticmethod
    def _commit_comment_from_gitlab_object(raw_comment, commit: str) -> CommitComment:
        return GitlabCommitComment(
            raw_comment=raw_comment,
            sha=commit,
        )

    def get_commit_comments(self, commit: str) -> list[CommitComment]:
        try:
            commit_object: ProjectCommit = self.gitlab_repo.commits.get(commit)
        except gitlab.exceptions.GitlabGetError as ex:
            logger.error(f"Commit {commit} was not found.")
            raise GitlabAPIException(f"Commit {commit} was not found.") from ex

        return [
            self._commit_comment_from_gitlab_object(comment, commit)
            for comment in commit_object.comments.list(all=True)
        ]

    def get_commit_comment(self, commit_sha: str, comment_id: int) -> CommitComment:
        try:
            commit_object: ProjectCommit = self.gitlab_repo.commits.get(commit_sha)
        except gitlab.exceptions.GitlabGetError as ex:
            logger.error(f"Commit with SHA {commit_sha} was not found: {ex}")
            raise GitlabAPIException(
                f"Commit with SHA {commit_sha} was not found.",
            ) from ex

        try:
            discussions = commit_object.discussions.list(all=True)
            comment = None

            for discussion in discussions:
                note_ids = [note["id"] for note in discussion.attributes["notes"]]
                if comment_id in note_ids:
                    comment = discussion.notes.get(comment_id)
                    break

            if comment is None:
                raise GitlabAPIException(
                    f"Comment with ID {comment_id} not found in commit {commit_sha}.",
                )

        except gitlab.exceptions.GitlabGetError as ex:
            logger.error(f"Failed to retrieve comment with ID {comment_id}: {ex}")
            raise GitlabAPIException(
                f"Failed to retrieve comment with ID {comment_id}.",
            ) from ex

        return self._commit_comment_from_gitlab_object(comment, commit_sha)

    @indirect(GitlabCommitFlag.set)
    def set_commit_status(
        self,
        commit: str,
        state: Union[CommitStatus, str],
        target_url: str,
        description: str,
        context: str,
        trim: bool = False,
    ) -> "CommitFlag":
        pass

    @indirect(GitlabCommitFlag.get)
    def get_commit_statuses(self, commit: str) -> list[CommitFlag]:
        pass

    def get_git_urls(self) -> dict[str, str]:
        return {
            "git": self.gitlab_repo.attributes["http_url_to_repo"],
            "ssh": self.gitlab_repo.attributes["ssh_url_to_repo"],
        }

    def fork_create(self, namespace: Optional[str] = None) -> "GitlabProject":
        data = {}
        if namespace:
            data["namespace_path"] = namespace

        try:
            fork = self.gitlab_repo.forks.create(data=data)
        except gitlab.GitlabCreateError as ex:
            logger.error(f"Repo {self.gitlab_repo} cannot be forked")
            raise GitlabAPIException(
                f"Repo {self.gitlab_repo} cannot be forked",
            ) from ex
        logger.debug(f"Forked to {fork.namespace['full_path']}/{fork.path}")
        return GitlabProject(
            namespace=fork.namespace["full_path"],
            service=self.service,
            repo=fork.path,
        )

    def change_token(self, new_token: str):
        self.service.change_token(new_token)

    def get_branches(self) -> list[str]:
        return [branch.name for branch in self.gitlab_repo.branches.list(all=True)]

    def get_commits(self, ref: Optional[str] = None) -> list[str]:
        ref = ref or self.default_branch
        return [
            commit.id
            for commit in self.gitlab_repo.commits.list(ref_name=ref, all=True)
        ]

    def get_file_content(
        self,
        path: str,
        ref: Optional[str] = None,
        headers: Optional[dict[str, str]] = None,
    ) -> str:
        ref = ref or self.default_branch
        # GitLab cannot resolve './'
        path = os.path.normpath(path)
        try:
            file = self.gitlab_repo.files.get(file_path=path, ref=ref)
            return file.decode().decode()
        except gitlab.exceptions.GitlabGetError as ex:
            if ex.response_code == 404:
                raise FileNotFoundError(f"File '{path}' on {ref} not found") from ex
            raise GitlabAPIException() from ex

    def get_files(
        self,
        ref: Optional[str] = None,
        filter_regex: Optional[str] = None,
        recursive: bool = False,
    ) -> list[str]:
        ref = ref or self.default_branch
        paths = [
            file_dict["path"]
            for file_dict in self.gitlab_repo.repository_tree(
                ref=ref,
                recursive=recursive,
                all=True,
            )
            if file_dict["type"] != "tree"
        ]
        if filter_regex:
            paths = list(filter_paths(paths, filter_regex))

        return paths

    @indirect(GitlabIssue.get_list)
    def get_issue_list(
        self,
        status: IssueStatus = IssueStatus.open,
        author: Optional[str] = None,
        assignee: Optional[str] = None,
        labels: Optional[list[str]] = None,
    ) -> list[Issue]:
        pass

    @indirect(GitlabIssue.get)
    def get_issue(self, issue_id: int) -> Issue:
        pass

    @indirect(GitlabIssue.create)
    def create_issue(
        self,
        title: str,
        body: str,
        private: Optional[bool] = None,
        labels: Optional[list[str]] = None,
        assignees: Optional[list[str]] = None,
    ) -> Issue:
        pass

    @indirect(GitlabPullRequest.get)
    def get_pr(self, pr_id: int) -> PullRequest:
        pass

    def get_tags(self) -> list["GitTag"]:
        tags = self.gitlab_repo.tags.list()
        return [GitTag(tag.name, tag.commit["id"]) for tag in tags]

    def _git_tag_from_tag_name(self, tag_name: str) -> GitTag:
        git_tag = self.gitlab_repo.tags.get(tag_name)
        return GitTag(name=git_tag.name, commit_sha=git_tag.commit["id"])

    @indirect(GitlabRelease.get_list)
    def get_releases(self) -> list[Release]:
        pass

    @indirect(GitlabRelease.get)
    def get_release(self, identifier=None, name=None, tag_name=None) -> GitlabRelease:
        pass

    @indirect(GitlabRelease.create)
    def create_release(
        self,
        tag: str,
        name: str,
        message: str,
        commit_sha: Optional[str] = None,
    ) -> GitlabRelease:
        pass

    @indirect(GitlabRelease.get_latest)
    def get_latest_release(self) -> Optional[GitlabRelease]:
        pass

    def list_labels(self):
        """
        Get list of labels in the repository.

        Returns:
            List of labels in the repository.
        """
        return list(self.gitlab_repo.labels.list())

    def get_forks(self) -> list["GitlabProject"]:
        try:
            forks = self.gitlab_repo.forks.list()
        except KeyError as ex:
            # > item = self._data[self._current]
            # > KeyError: 0
            # looks like some API weirdness
            raise OperationNotSupported(
                "Please upgrade python-gitlab to a newer version.",
            ) from ex
        return [
            GitlabProject(
                repo=fork.path,
                namespace=fork.namespace["full_path"],
                service=self.service,
            )
            for fork in forks
        ]

    def update_labels(self, labels):
        """
        Update the labels of the repository. (No deletion, only add not existing ones.)

        Args:
            labels: List of labels to be added.

        Returns:
            Number of added labels.
        """
        current_label_names = [la.name for la in list(self.gitlab_repo.labels.list())]
        changes = 0
        for label in labels:
            if label.name not in current_label_names:
                color = self._normalize_label_color(color=label.color)
                self.gitlab_repo.labels.create(
                    {
                        "name": label.name,
                        "color": color,
                        "description": label.description or "",
                    },
                )

                changes += 1
        return changes

    @staticmethod
    def _normalize_label_color(color):
        if not color.startswith("#"):
            return f"#{color}"
        return color

    def get_web_url(self) -> str:
        return self.gitlab_repo.web_url

    def get_sha_from_branch(self, branch: str) -> Optional[str]:
        try:
            return self.gitlab_repo.branches.get(branch).attributes["commit"]["id"]
        except GitlabGetError as ex:
            if ex.response_code == 404:
                return None
            raise GitlabAPIException from ex

    def get_contributors(self) -> set[str]:
        """
        Returns:
            Unique authors of the commits in the project.
        """

        def format_contributor(contributor: dict[str, Any]) -> str:
            return f"{contributor['name']} <{contributor['email']}>"

        return set(
            map(format_contributor, self.gitlab_repo.repository_contributors(all=True)),
        )

    def users_with_write_access(self) -> set[str]:
        return set(
            self._get_collaborators_with_given_access(
                access_levels=[
                    gitlab.const.DEVELOPER_ACCESS,
                    gitlab.const.MAINTAINER_ACCESS,
                    gitlab.const.OWNER_ACCESS,
                ],
            ),
        )
