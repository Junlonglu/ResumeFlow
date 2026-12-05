"""模块级与多模块简历提案校验单测（validate_propose_change / merge_section_update）。"""
import unittest

from app.services.ai_chat_service import validate_propose_change


CURRENT = {
    "basics": {"name": "张三", "title": "后端工程师", "location": "广州", "phone": "13800138000"},
    "summary": {"content": "五年前端经验"},
    "work": [
        {"id": "work_1", "company": "A 公司", "position": "后端", "start_date": "2020-2021"},
        {"id": "work_2", "company": "B 公司", "position": "前端", "start_date": "2021-2022"},
    ],
    "projects": [{"id": "project_1", "name": "项目一"}],
}


def _history():
    return [
        {"role": "user", "content": "把 A 公司那段经历改成 2021-2022 的实习经历"},
        {"role": "assistant", "content": "好的，我已准备好修改方案。"},
    ]


def _validate_single(
    current_data,
    section,
    proposed,
    *_unused,
    removed_ids=None,
):
    entry = {"section": section, "proposed": proposed}
    if removed_ids is not None:
        entry["removed_ids"] = removed_ids
    return validate_propose_change(current_data, [entry])


class ValidateSectionUpdateTest(unittest.TestCase):
    def test_field_level_location_change_via_basics_section(self):
        merged, suggestions, issue = _validate_single(
            CURRENT, "basics", {"location": "深圳"}, _history(), "把地点改成深圳"
        )
        self.assertEqual(issue, "")
        self.assertEqual(merged["basics"]["location"], "深圳")
        self.assertEqual(merged["basics"]["name"], "张三")
        self.assertIn("基本信息", suggestions[0])

    def test_list_item_patched_by_id_keeps_siblings(self):
        merged, suggestions, issue = _validate_single(
            CURRENT,
            "work",
            [{"id": "work_1", "position": "实习"}],
            _history(),
            "把 A 公司的经历改成实习经历",
        )
        self.assertEqual(issue, "")
        self.assertEqual(len(merged["work"]), 2)
        self.assertEqual(merged["work"][0]["position"], "实习")
        self.assertEqual(merged["work"][1]["company"], "B 公司")

    def test_entry_with_unknown_field_is_blocked(self):
        merged, suggestions, issue = _validate_single(
            {}, "skills", [{"name": "大模型应用", "items": ["RAG", "LangChain"]}], _history(), "补一下技能"
        )
        self.assertIsNone(merged)
        self.assertEqual(suggestions, [])
        self.assertIn("items", issue)
        self.assertIn("keywords", issue)

    def test_award_with_title_field_is_blocked(self):
        merged, suggestions, issue = _validate_single(
            {}, "awards", [{"title": "国家奖学金"}], _history(), "加个奖项"
        )
        self.assertIsNone(merged)
        self.assertIn("title", issue)
        self.assertIn("name", issue)

    def test_no_actual_change_is_reported(self):
        merged, suggestions, issue = _validate_single(
            CURRENT, "summary", {"content": "五年前端经验"}, _history()
        )
        self.assertIsNone(merged)
        self.assertEqual(suggestions, [])
        self.assertIn("变化", issue)

    def test_unknown_section_is_rejected(self):
        merged, suggestions, issue = _validate_single(CURRENT, "hobbies", [{"id": "x"}], _history())
        self.assertIsNone(merged)
        self.assertEqual(suggestions, [])
        self.assertTrue(issue)

    def test_empty_proposal_is_rejected(self):
        for proposed in (None, [], {}, [{"id": "work_999", "company": ""}]):
            with self.subTest(proposed=proposed):
                merged, suggestions, issue = _validate_single(CURRENT, "work", proposed, _history())
                self.assertIsNone(merged)
                self.assertEqual(suggestions, [])
                self.assertTrue(issue)

    def test_explicit_removal_is_a_valid_change(self):
        merged, suggestions, issue = _validate_single(
            CURRENT, "work", [], _history(), "删除 A 公司的经历", removed_ids=["work_1"]
        )
        self.assertEqual(issue, "")
        self.assertEqual([item["id"] for item in merged["work"]], ["work_2"])
        self.assertTrue(suggestions)

    def test_appending_a_new_list_entry_survives_validation(self):
        merged, suggestions, issue = _validate_single(
            {"education": [{"id": "edu_1", "school": "甲大学"}]},
            "education",
            [{"school": "乙大学", "degree": "硕士"}],
            [{"role": "user", "content": "新增一段教育经历"}],
            "新增一段教育经历",
        )
        self.assertEqual(issue, "")
        self.assertEqual(len(merged["education"]), 2)
        self.assertEqual(merged["education"][1]["school"], "乙大学")
        self.assertTrue(merged["education"][1]["id"].startswith("edu_"))


class MergeListSectionTest(unittest.TestCase):
    def test_non_dict_legacy_entries_are_preserved(self):
        # Older resumes may hold plain-string entries; a merge must keep them
        # verbatim instead of silently emptying the section.
        from app.services.ai_chat_service import merge_section_update

        current = {"awards": ["旧版字符串奖项", {"id": "award_1", "name": "校奖学金"}]}
        merged = merge_section_update(current, "awards", [{"name": "国奖"}])
        self.assertEqual(merged["awards"][0], "旧版字符串奖项")
        self.assertEqual(len(merged["awards"]), 3)
        self.assertEqual(merged["awards"][1]["name"], "校奖学金")


class ValidateProposeChangeTest(unittest.TestCase):
    def test_applies_multiple_sections_atomically(self):
        merged, suggestions, issue = validate_propose_change(
            CURRENT,
            [
                {"section": "work", "proposed": [{"id": "work_1", "position": "实习"}]},
                {"section": "basics", "proposed": {"location": "深圳"}},
            ],
        )
        self.assertEqual(issue, "")
        self.assertEqual(merged["work"][0]["position"], "实习")
        self.assertEqual(merged["work"][1]["company"], "B 公司")
        self.assertEqual(merged["basics"]["location"], "深圳")

    def test_missed_section_field_in_single_update_reevaluated_by_id(self):
        # Updates targeting the same list section as separate entries are both applied.
        merged, suggestions, issue = validate_propose_change(
            CURRENT,
            [
                {"section": "work", "proposed": [{"id": "work_1", "position": "实习"}]},
                {"section": "work", "proposed": [{"id": "work_2", "position": "高级前端"}]},
            ],
        )
        self.assertEqual(issue, "")
        self.assertEqual(merged["work"][0]["position"], "实习")
        self.assertEqual(merged["work"][1]["position"], "高级前端")

    def test_unknown_field_inside_propose_is_blocked(self):
        merged, suggestions, issue = validate_propose_change(
            CURRENT,
            [{"section": "skills", "proposed": [{"name": "前端", "items": ["Vue"]}]}],
        )
        self.assertIsNone(merged)
        self.assertIn("items", issue)

    def test_empty_scoped_updates_are_rejected(self):
        for updates in (None, [], [{"section": "nope", "proposed": [{"id": "x"}]}]):
            with self.subTest(updates=updates):
                merged, suggestions, issue = validate_propose_change(CURRENT, updates)
                self.assertIsNone(merged)
                self.assertEqual(suggestions, [])
                self.assertTrue(issue)

    def test_no_detectable_change_is_reported(self):
        merged, suggestions, issue = validate_propose_change(
            CURRENT,
            [{"section": "summary", "proposed": {"content": "五年前端经验"}}],
        )
        self.assertIsNone(merged)
        self.assertEqual(suggestions, [])
        self.assertIn("变化", issue)


class PendingRebaseAndDiffTest(unittest.TestCase):
    def test_rebase_preserves_unconflicted_ai_section_while_user_edit_wins_conflict(self):
        """AI 改了项目+实习，期间用户手改了项目亮点：项目亮点保留手改，项目 tech_stack 与实习改动全部保留。"""
        from app.services.ai_chat.changes import rebase_pending_snapshot

        base = {
            "projects": [{"id": "project_1", "name": "商城", "tech_stack": "Redis, Go", "highlights": ["旧亮点"]}],
            "work": [{"id": "work_1", "company": "A 公司", "position": "实习", "highlights": ["旧实习"]}],
        }
        pending = {
            "projects": [{"id": "project_1", "name": "商城", "tech_stack": "Go, Redis", "highlights": ["AI 亮点"]}],
            "work": [{"id": "work_1", "company": "A 公司", "position": "实习", "highlights": ["AI 实习亮点"]}],
        }
        current = {
            "projects": [{"id": "project_1", "name": "商城", "tech_stack": "Redis, Go", "highlights": ["用户手改亮点"]}],
            "work": [{"id": "work_1", "company": "A 公司", "position": "实习", "highlights": ["旧实习"]}],
        }

        rebased = rebase_pending_snapshot(base, pending, current)
        self.assertEqual(rebased["projects"][0]["highlights"], ["用户手改亮点"], "冲突字段以用户手改为准")
        self.assertEqual(rebased["projects"][0]["tech_stack"], "Go, Redis", "未冲突字段保留 AI 改动")
        self.assertEqual(rebased["work"][0]["highlights"], ["AI 实习亮点"], "未碰过的模块完整保留 AI 改动")

    def test_rebase_merges_nested_custom_section_items_independently(self):
        """同一自定义模块下，AI 改条目 1、用户手改条目 2，两者互不冲突全部保留。"""
        from app.services.ai_chat.changes import rebase_pending_snapshot

        base = {
            "custom_sections": [
                {
                    "id": "custom_1",
                    "title": "竞赛经历",
                    "preset_type": "competitions",
                    "items": [
                        {"id": "c_1", "name": "蓝桥杯", "award": "省二"},
                        {"id": "c_2", "name": "ACM", "award": "铜奖"},
                    ],
                }
            ]
        }
        pending = {
            "custom_sections": [
                {
                    "id": "custom_1",
                    "title": "竞赛经历",
                    "preset_type": "competitions",
                    "items": [
                        {"id": "c_1", "name": "蓝桥杯", "award": "国一"},
                        {"id": "c_2", "name": "ACM", "award": "铜奖"},
                    ],
                }
            ]
        }
        current = {
            "custom_sections": [
                {
                    "id": "custom_1",
                    "title": "竞赛经历",
                    "preset_type": "competitions",
                    "items": [
                        {"id": "c_1", "name": "蓝桥杯", "award": "省二"},
                        {"id": "c_2", "name": "ACM", "award": "银奖"},
                    ],
                }
            ]
        }

        rebased = rebase_pending_snapshot(base, pending, current)
        items = rebased["custom_sections"][0]["items"]
        self.assertEqual(items[0]["award"], "国一")
        self.assertEqual(items[1]["award"], "银奖")

    def test_rebase_respects_user_edit_over_ai_delete_and_allocates_new_id_on_add_collision(self):
        from app.services.ai_chat.changes import rebase_pending_snapshot

        base = {"awards": [{"id": "award_1", "name": "旧奖"}]}
        # AI 删了 award_1 并新增 award_2
        pending = {"awards": [{"id": "award_2", "name": "AI 新奖"}]}
        # 用户手改了 award_1 且自己也新增了 award_2
        current = {"awards": [{"id": "award_1", "name": "用户改过的奖"}, {"id": "award_2", "name": "用户新奖"}]}

        rebased = rebase_pending_snapshot(base, pending, current)
        names = [item["name"] for item in rebased["awards"]]
        self.assertEqual(names, ["用户改过的奖", "用户新奖", "AI 新奖"])
        ids = [item["id"] for item in rebased["awards"]]
        self.assertEqual(len(set(ids)), 3, "撞 id 时自动分配新 id")

    def test_extract_pending_draft_diff_only_includes_changed_entries(self):
        from app.services.ai_chat.changes import extract_pending_draft_diff

        pending = {
            **CURRENT,
            "basics": {**CURRENT["basics"], "location": "深圳"},
            "work": [
                {"id": "work_1", "company": "A 公司", "position": "高级后端", "start_date": "2020-2021"},
            ],
        }
        diff = extract_pending_draft_diff(CURRENT, pending)
        self.assertEqual(diff["basics"], {"location": "深圳"})
        self.assertEqual(diff["work"]["items"], [{"id": "work_1", "company": "A 公司", "position": "高级后端", "start_date": "2020-2021"}])
        self.assertEqual(diff["work"]["removed_ids"], ["work_2"])
        self.assertNotIn("summary", diff)
        self.assertNotIn("projects", diff)

    def test_merge_pending_info_fragments_deduplicates_preserving_order(self):
        from app.services.ai_chat.changes import merge_pending_info_fragments

        a = [{"kind": "award", "title": "蓝桥杯", "payload": {"name": "蓝桥杯"}}]
        b = [
            {"kind": "award", "title": "蓝桥杯", "payload": {"name": "蓝桥杯"}},
            {"kind": "project", "title": "商城", "payload": {"name": "商城"}},
        ]
        merged = merge_pending_info_fragments(a, b)
        self.assertEqual([item["title"] for item in merged], ["蓝桥杯", "商城"])

    def test_rebase_nested_layout_dict_when_base_omits_key(self):
        from app.services.ai_chat.changes import rebase_pending_snapshot

        base = {"layout": {"section_order": ["basics", "work"]}}
        pending = {"layout": {"section_order": ["basics", "work"], "section_titles": {"work": "职业履历"}}}
        current = {"layout": {"section_order": ["basics", "work"], "section_titles": {"basics": "基本资料"}}}

        rebased = rebase_pending_snapshot(base, pending, current)
        self.assertEqual(rebased["layout"]["section_titles"], {"basics": "基本资料", "work": "职业履历"})

    def test_layout_title_and_hidden_changes_produce_suggestions(self):
        from app.services.ai_chat.changes import _actual_change_suggestions

        before = {"layout": {"section_order": ["basics", "work"], "section_titles": {}, "hidden_sections": []}}
        after = {
            "layout": {
                "section_order": ["basics", "work"],
                "section_titles": {"work": "职业履历"},
                "hidden_sections": ["awards"],
                "field_labels": {"phone": "手机"},
            }
        }
        suggestions = _actual_change_suggestions(before, after)
        self.assertIn("已修改：模块标题", suggestions)
        self.assertIn("已修改：模块显示状态", suggestions)
        self.assertIn("已修改：字段显示名称", suggestions)


if __name__ == "__main__":
    unittest.main()
