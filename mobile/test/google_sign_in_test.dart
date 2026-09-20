// "Continue with Google" (batch step 5) — Android sign-in wired to
// POST /auth/google via GoogleSignInService + AuthApi.googleAuth.
//
//   flutter test test/google_sign_in_test.dart

import 'package:carecart/src/core/api_client.dart';
import 'package:carecart/src/features/onboarding/onboarding_screen.dart';
import 'package:carecart/src/state/onboarding_state.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';

import 'support/fake_backend.dart';

ProviderContainer _container({
  FakeAuthApi? auth,
  FakeGoogleSignInService? google,
}) {
  final c = ProviderContainer(
    overrides: fakeBackendOverrides(auth: auth, google: google),
  );
  addTearDown(c.dispose);
  return c;
}

void main() {
  test('new Google user lands on the profile steps with a stored session', () async {
    final auth = FakeAuthApi(isNewUser: true);
    final google = FakeGoogleSignInService(idToken: 'tok-123');
    final c = _container(auth: auth, google: google);
    final flow = c.read(onboardingFlowProvider.notifier);

    await flow.signInWithGoogle();

    final st = c.read(onboardingFlowProvider);
    expect(st.oScreen, OnbScreen.steps);
    expect(st.oStep, 0);
    expect(st.oBusy, isFalse);
    expect(st.oError, isNull);
    expect(google.calls, 1);
    expect(auth.googleTokens, ['tok-123']); // token forwarded to the backend
    expect(c.read(authTokenProvider), 'fake.access.google'); // signed in
  });

  test('returning Google user goes straight to done (hands off to the app)', () async {
    final c = _container(auth: FakeAuthApi(isNewUser: false));
    final flow = c.read(onboardingFlowProvider.notifier);

    await flow.signInWithGoogle();

    final st = c.read(onboardingFlowProvider);
    expect(st.oScreen, OnbScreen.done);
    expect(st.oBusy, isFalse);
    expect(c.read(authTokenProvider), 'fake.access.google');
  });

  test('cancelling the Google picker is silent — stays on login, no error', () async {
    final auth = FakeAuthApi();
    final c = _container(
      auth: auth,
      google: FakeGoogleSignInService(cancelled: true),
    );
    final flow = c.read(onboardingFlowProvider.notifier);

    await flow.signInWithGoogle();

    final st = c.read(onboardingFlowProvider);
    expect(st.oScreen, OnbScreen.login);
    expect(st.oError, isNull);
    expect(st.oBusy, isFalse);
    expect(auth.googleTokens, isEmpty); // never reached the backend
  });

  test('a Google-side failure surfaces an inline error', () async {
    final c = _container(
      google: FakeGoogleSignInService(failMessage: 'no Play services'),
    );
    final flow = c.read(onboardingFlowProvider.notifier);

    await flow.signInWithGoogle();

    final st = c.read(onboardingFlowProvider);
    expect(st.oScreen, OnbScreen.login);
    expect(st.oError, 'no Play services');
    expect(st.oBusy, isFalse);
  });

  test('a backend rejection of the token surfaces an inline error', () async {
    final c = _container(
      auth: FakeAuthApi(googleFails: 'That Google sign-in could not be verified.'),
    );
    final flow = c.read(onboardingFlowProvider.notifier);

    await flow.signInWithGoogle();

    final st = c.read(onboardingFlowProvider);
    expect(st.oError, 'That Google sign-in could not be verified.');
    expect(st.oScreen, OnbScreen.login);
    expect(c.read(authTokenProvider), isNull); // not signed in
  });

  testWidgets('tapping "Continue with Google" runs the flow into the steps',
      (tester) async {
    tester.view.physicalSize = const Size(430, 920);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final google = FakeGoogleSignInService();
    final container = ProviderContainer(
      overrides: fakeBackendOverrides(
        auth: FakeAuthApi(isNewUser: true),
        google: google,
      ),
    );
    addTearDown(container.dispose);

    await tester.pumpWidget(UncontrolledProviderScope(
      container: container,
      child: const MaterialApp(home: OnboardingScreen()),
    ));
    await tester.pump();

    expect(container.read(onboardingFlowProvider).oScreen, OnbScreen.login);
    await tester.tap(find.text('Continue with Google'));
    await tester.pumpAndSettle();

    expect(google.calls, 1);
    expect(container.read(onboardingFlowProvider).oScreen, OnbScreen.steps);
    expect(find.text('A few things about you'), findsOneWidget);
  });
}
