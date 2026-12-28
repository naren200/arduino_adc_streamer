from test_gui_force_display import app,window


def test_approved_tab_order_and_current_help_are_7953_only(window,app):
    assert [window.tabs.tabText(i) for i in range(window.tabs.count())]==[
        'V1 Fit - Auto','V1 Fit - Manual','V2 Fit','Force Calibration','Force Display','Scope Test','Settings','Help']
    text=window.help_browser.toPlainText()
    for phrase in ('Calculation method','Fit drift','Drift correction','Equivalent 1-channel loading rate',
                   'Connected arrays','obsolete','v12d 7/28/26','capture-path timing','t0'):
        assert phrase.lower() in text.lower()
    window.disconnect_device()
    assert window.select_board('TestBoard_ADC124')
    assert [window.tabs.tabText(i) for i in range(2)]==['Automatic','Manual']
    assert all(window.tabs.tabText(i)!='V2 Fit' for i in range(window.tabs.count()))
