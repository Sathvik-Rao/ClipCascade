import {NativeModules} from 'react-native';
import {EventType} from '@notifee/react-native';
import {handleNotificationEvent, CAPTURE_ACTION_ID} from '../NotificationEvents';

const bridge = NativeModules.NativeBridgeModule;

describe('notification events', () => {
  beforeEach(() => {
    bridge.requestClipboardCapture.mockClear();
    bridge.openDownloadDirectory = jest.fn(async () => {});
  });

  test('"Share clipboard now" asks for one capture', async () => {
    await handleNotificationEvent({
      type: EventType.ACTION_PRESS,
      detail: {pressAction: {id: CAPTURE_ACTION_ID}, notification: {id: 'sync'}},
    });
    expect(bridge.requestClipboardCapture).toHaveBeenCalledTimes(1);
    expect(bridge.openDownloadDirectory).not.toHaveBeenCalled();
  });

  test('a plain tap on the sync notification does not capture', async () => {
    await handleNotificationEvent({
      type: EventType.PRESS,
      detail: {pressAction: {id: 'default'}, notification: {id: 'sync'}},
    });
    expect(bridge.requestClipboardCapture).not.toHaveBeenCalled();
  });

  test('a download notification still opens its folder', async () => {
    await handleNotificationEvent({
      type: EventType.ACTION_PRESS,
      detail: {
        pressAction: {id: 'open-download-folder'},
        notification: {id: 'n1', data: {downloadDirectory: 'content://folder', downloadId: 'd1'}},
      },
    });
    expect(bridge.openDownloadDirectory).toHaveBeenCalledWith('content://folder');
    expect(bridge.requestClipboardCapture).not.toHaveBeenCalled();
  });

  test('foreground and background events reach the same handler', () => {
    // A tap made while another app is in front arrives as a background event;
    // the capture action used to be handled only in the foreground.
    jest.isolateModules(() => {
      jest.doMock('../App', () => () => null);
      const notifee = require('@notifee/react-native').default;
      notifee.onBackgroundEvent.mockClear();
      notifee.onForegroundEvent.mockClear();
      require('../index');
      const handler = require('../NotificationEvents').handleNotificationEvent;
      expect(notifee.onBackgroundEvent).toHaveBeenCalledWith(handler);
      expect(notifee.onForegroundEvent).toHaveBeenCalledWith(handler);
    });
  });
});
