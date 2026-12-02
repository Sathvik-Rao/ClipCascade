/**
 * @format
 */

jest.mock('@notifee/react-native', () => ({
  __esModule: true,
  default: {
    cancelAllNotifications: jest.fn(),
    cancelNotification: jest.fn(),
    createChannel: jest.fn(async () => 'ClipCascade'),
    displayNotification: jest.fn(),
    openBatteryOptimizationSettings: jest.fn(),
    openPowerManagerSettings: jest.fn(),
    registerForegroundService: jest.fn(),
    stopForegroundService: jest.fn(),
  },
  AndroidImportance: { HIGH: 4 },
}));

jest.mock('@react-native-documents/picker', () => ({
  pickDirectory: jest.fn(),
  isCancel: jest.fn(() => false),
}));

jest.mock('@react-native-module/pbkdf2', () => ({
  pbkdf2: jest.fn(),
}));

jest.mock('../AsyncStorageManagement', () => ({
  setDataInAsyncStorage: jest.fn(),
  getDataFromAsyncStorage: jest.fn(async () => null),
  getMultipleDataFromAsyncStorage: jest.fn(async () => ({})),
  clearAsyncStorage: jest.fn(),
}));

jest.mock('../StartForegroundService', () =>
  jest.fn(async () => [true, '']),
);

import React from 'react';
import { NativeModules, PermissionsAndroid, Text, TextInput, TouchableOpacity } from 'react-native';
import ReactTestRenderer from 'react-test-renderer';
import App from '../App';
import { getDataFromAsyncStorage } from '../AsyncStorageManagement';

NativeModules.NativeBridgeModule = {
  clearCookies: jest.fn(),
  clearImageCache: jest.fn(),
  getCookies: jest.fn(async () => ''),
  getFlagsSync: jest.fn(() =>
    JSON.stringify({
      wsIsRunning: 'false',
      wsStatusMessage: '',
      server_mode: 'P2S',
      p2pStatusMessage: '',
      filesAvailableToDownload: 'false',
    }),
  ),
  stopWorkManager: jest.fn(),
  disarmServiceRecovery: jest.fn(),
};

jest.spyOn(PermissionsAndroid, 'request').mockResolvedValue('granted');

global.fetch = jest.fn(async () => ({
  ok: false,
  json: async () => ({}),
  text: async () => '',
})) as jest.Mock;

test('renders correctly', async () => {
  let renderer;

  await ReactTestRenderer.act(async () => {
    renderer = ReactTestRenderer.create(<App />);
    await new Promise(resolve => setTimeout(resolve, 0));
  });

  await ReactTestRenderer.act(async () => {
    renderer.unmount();
    await new Promise(resolve => setTimeout(resolve, 350));
  });
});

test('logout opens server settings when the old server is unreachable', async () => {
  (getDataFromAsyncStorage as jest.Mock).mockImplementation(async key => {
    if (key === 'wsIsRunning') return 'true';
    if (key === 'echo') return 'pong';
    return null;
  });
  (global.fetch as jest.Mock).mockImplementation(async url => {
    if (url.endsWith('/logout')) throw new TypeError('Network request failed');
    return { ok: false, json: async () => ({}), text: async () => '' };
  });
  let renderer;
  try {
    await ReactTestRenderer.act(async () => {
      renderer = ReactTestRenderer.create(<App />);
    });
    await ReactTestRenderer.act(async () => {
      await new Promise(resolve => setTimeout(resolve, 200));
    });
    const logout = renderer.root.findAllByType(TouchableOpacity).find(button =>
      button.findAllByType(Text).some(text => text.props.children === 'Logout'),
    );
    expect(logout).toBeDefined();
    await ReactTestRenderer.act(async () => {
      await logout.props.onPress();
    });
    expect(renderer.root.findAllByType(TextInput).length).toBeGreaterThanOrEqual(3);
    expect(NativeModules.NativeBridgeModule.clearCookies).toHaveBeenCalled();
    expect(NativeModules.NativeBridgeModule.disarmServiceRecovery).toHaveBeenCalled();
  } finally {
    await ReactTestRenderer.act(async () => {
      renderer?.unmount();
      await new Promise(resolve => setTimeout(resolve, 350));
    });
    (getDataFromAsyncStorage as jest.Mock).mockResolvedValue(null);
  }
});
