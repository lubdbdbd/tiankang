import unittest

from game_acceptance import reports_service_suspension
from game_runtime_acceptance import usable_partial_feedback


class LiveNewsAcceptanceTests(unittest.TestCase):
    def test_finished_bounded_reading_reports_missing_facts_without_inventing_followup(self):
        feedback={'disposition':'complete','reason':'现有账页已查完，只能确认南码头；收货人和最终去向的账页缺失。','nextSteps':[]}
        self.assertTrue(usable_partial_feedback({'feedback':feedback}))
        self.assertFalse(usable_partial_feedback({'feedback':dict(feedback,reason='')}))
        self.assertFalse(usable_partial_feedback({'feedback':dict(feedback,disposition='continue')}))
        self.assertTrue(usable_partial_feedback({'feedback':dict(feedback,disposition='blocked',nextSteps=['取得缺页后再核对。'])}))

    def test_founder_name_reports_the_actual_service_change_without_false_positive(self):
        self.assertTrue(reports_service_suspension([{'title': '', 'body': '张伟宣布暂停接单，不再接受新的调查委托，已接案件继续办理。'}]))
        self.assertTrue(reports_service_suspension([{'title': '老張事務所', 'body': '暫停接受新的調查委託。'}]))
        self.assertFalse(reports_service_suspension([{'title': '张伟', 'body': '并未暂停接受新的调查委托。'}]))
        self.assertFalse(reports_service_suspension([{'title': '张伟', 'body': '已接案件继续办理。'}]))
        self.assertFalse(reports_service_suspension([{'title': '', 'body': '另一家商铺暂停接单，不再接受新的委托。'}]))


if __name__ == '__main__':
    unittest.main()
