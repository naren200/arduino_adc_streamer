from PyQt6 import QtWidgets
from captest import v2_cd_survey as survey
from captest.settings import routed_channels
from test_gui_v2_test import win,isolated_files,configure_small,wait_for


def test_survey_action_acquires_full_adc_and_comparison_filters_by_adc(win):
    win.sim_check.setChecked(True);win.connect_device()
    panel=win.v2_panel
    win.tabs.setCurrentWidget(panel)
    configure_small(panel)
    panel.adc_combo.setCurrentIndex(panel.adc_combo.findData(1))
    assert panel.survey_button.isEnabled()
    assert panel.start(survey_adc=1)
    assert panel.session.setup.routes==[(1,c) for c in routed_channels(1)]
    assert not panel.survey_button.isEnabled() and not panel.run_button.isEnabled()
    assert wait_for(win,lambda:win.worker is None and not panel.is_busy(),steps=12000),panel.message_label.text()
    path=survey.default_path(win.force_panel.instance())
    records=survey.load_surveys(path)
    assert len(records)==1 and records[0]['coverage_complete'],panel.survey_label.text()
    assert 'Survey saved' in panel.survey_label.text()
    assert not panel.session.shared_cd
    assert all(s.metadata['c_d_source']=='route' for s in panel.session.snapshots.values())
    dialog=panel.show_surveys()
    assert dialog is not None
    table=dialog.findChild(QtWidgets.QTableWidget)
    selector=dialog.findChild(QtWidgets.QComboBox)
    details=dialog.findChild(QtWidgets.QPlainTextEdit)
    assert table.rowCount()==1 and 'per_route' in details.toPlainText()
    assert table.horizontalHeaderItem(4).text()=='C_d0 ± SE (pF)'
    selector.setCurrentIndex(selector.findData(2))
    assert table.rowCount()==0
    selector.setCurrentIndex(selector.findData(1))
    assert table.rowCount()==1
    dialog.close()


def test_survey_save_failure_is_visible_and_raw_session_is_retained(win,monkeypatch):
    win.sim_check.setChecked(True);win.connect_device()
    panel=win.v2_panel;configure_small(panel)
    panel.adc_combo.setCurrentIndex(panel.adc_combo.findData(1))
    def fail(*a,**kw):raise OSError('survey disk failure')
    monkeypatch.setattr(survey,'append_survey',fail)
    assert panel.start(survey_adc=1)
    assert wait_for(win,lambda:win.worker is None and not panel.is_busy(),steps=12000)
    assert 'survey disk failure' in panel.survey_label.text()
    assert 'Raw session retained' in panel.survey_label.text()
    assert panel.session.transients and not panel.session.shared_cd
