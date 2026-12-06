import {NativeModules} from 'react-native';
import {EventType} from '@notifee/react-native';
import {handleDownloadNotification} from './DownloadNotifications';

export const CAPTURE_ACTION_ID = 'capture_clipboard_now';

// One handler for notification events, foreground and background alike.
//
// "Share clipboard now" on the sync notification is usually tapped while
// another app is in front, and Notifee then delivers it as a background
// event. Only a foreground handler acted on it, so the button did nothing
// unless ClipCascade was already on screen. The request now takes the Quick
// Settings tile's path: it is held natively until the sync service can send,
// and the clipboard is read once the app, which the tap opens, has focus.
export const handleNotificationEvent = async event => {
  const {type, detail} = event || {};
  if (type === EventType.ACTION_PRESS && detail?.pressAction?.id === CAPTURE_ACTION_ID) {
    NativeModules.NativeBridgeModule.requestClipboardCapture();
    return;
  }
  await handleDownloadNotification(event);
};
