/**
 * Project links and the on-demand donation lookup.
 *
 * @format
 */

import React from 'react';
import ReactTestRenderer from 'react-test-renderer';
import AsyncStorage from '@react-native-async-storage/async-storage';
import {
  GITHUB_URL,
  HELP_URL,
  METADATA_URL,
  openDonateLink,
} from '../ProjectLinks';

const response = (body, ok = true, status = 200) => ({
  ok,
  status,
  json: async () => body,
});

describe('project links', () => {
  test('GitHub and help point at this project', () => {
    expect(GITHUB_URL).toBe('https://github.com/Sathvik-Rao/ClipCascade');
    expect(HELP_URL).toBe(
      'https://github.com/Sathvik-Rao/ClipCascade/blob/main/README.md',
    );
  });
});

describe('donation link', () => {
  const PAYPAL = 'https://www.paypal.com/donate/?business=ABC&currency_code=USD';

  test('is fetched, checked against the allow-list and opened on request', async () => {
    const fetchRequest = jest.fn(async () => response({funding: PAYPAL}));
    const openUrl = jest.fn(async () => {});
    await expect(openDonateLink({fetchRequest, openUrl})).resolves.toBe(PAYPAL);
    expect(fetchRequest).toHaveBeenCalledTimes(1);
    expect(fetchRequest.mock.calls[0][0]).toBe(METADATA_URL);
    expect(openUrl).toHaveBeenCalledWith(PAYPAL);
  });

  test.each([
    ['a link to an unlisted host', response({funding: 'https://evil.example/pay'})],
    ['a cleartext link', response({funding: 'http://www.paypal.com/donate'})],
    ['an intent link', response({funding: 'intent://pay#Intent;end'})],
    ['a link that is not a string', response({funding: {url: PAYPAL}})],
    ['metadata without a link', response({})],
    ['metadata that is not an object', response(null)],
    ['an HTTP error', response({funding: PAYPAL}, false, 404)],
  ])('refuses %s', async (_name, reply) => {
    const openUrl = jest.fn();
    await expect(
      openDonateLink({fetchRequest: async () => reply, openUrl}),
    ).rejects.toThrow();
    expect(openUrl).not.toHaveBeenCalled();
  });

  test('reports a network failure and malformed JSON', async () => {
    const openUrl = jest.fn();
    await expect(
      openDonateLink({
        fetchRequest: async () => {
          throw new Error('offline');
        },
        openUrl,
      }),
    ).rejects.toThrow('offline');
    await expect(
      openDonateLink({
        fetchRequest: async () => ({
          ok: true,
          json: async () => {
            throw new SyntaxError('bad json');
          },
        }),
        openUrl,
      }),
    ).rejects.toThrow('bad json');
    expect(openUrl).not.toHaveBeenCalled();
  });

  test('reports a link that cannot be opened', async () => {
    await expect(
      openDonateLink({
        fetchRequest: async () => response({funding: PAYPAL}),
        openUrl: async () => {
          throw new Error('no browser');
        },
      }),
    ).rejects.toThrow('no browser');
  });
});

describe('app start', () => {
  const VERSION_MANIFEST_URL =
    'https://raw.githubusercontent.com/Sathvik-Rao/ClipCascade/main/version.json';

  test('requests no project metadata, with update notifications on or off', async () => {
    for (const updates of ['true', 'false']) {
      await AsyncStorage.clear();
      await AsyncStorage.setItem('update_notifications', JSON.stringify(updates));
      global.fetch = jest.fn(async () => ({
        ok: false,
        status: 401,
        text: async () => '',
        json: async () => ({}),
      }));
      const App = require('../App').default;
      let renderer;
      await ReactTestRenderer.act(async () => {
        renderer = ReactTestRenderer.create(<App />);
      });
      try {
        // Long enough for initialisation to reach the login page.
        await ReactTestRenderer.act(async () => {
          await new Promise(resolve => setTimeout(resolve, 600));
        });
        const requested = global.fetch.mock.calls.map(([url]) => String(url));
        expect(requested.filter(url => url.includes('metadata.json'))).toEqual([]);
        // The version manifest lives in the same repository. The update check
        // may ask for it while update notifications are on; nothing else is
        // requested from the repository, and nothing at all while they are off.
        const fromRepository = requested.filter(url => url.includes('Sathvik-Rao'));
        expect(fromRepository.filter(url => url !== VERSION_MANIFEST_URL)).toEqual([]);
        if (updates === 'false') {
          expect(fromRepository).toEqual([]);
        }
        // The session check did run, so the absence above is meaningful.
        expect(requested.some(url => url.endsWith('/validate-session'))).toBe(true);
        // Donate is offered without any lookup having happened.
        expect(JSON.stringify(renderer.toJSON())).toContain('DONATE');
      } finally {
        // Always unmount: the app polls native flags for as long as it lives.
        await ReactTestRenderer.act(async () => {
          renderer.unmount();
          await new Promise(resolve => setTimeout(resolve, 350));
        });
      }
    }
  });
});
