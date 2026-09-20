// The system Back button / gesture is intercepted by MainAppShell's PopScope
// and pops our own screen stack (mainAppProvider) instead of closing the app.
//
//   flutter test test/back_button_test.dart

import 'package:carecart/src/features/app_shell.dart';
import 'package:carecart/src/features/fit/fit_screen.dart';
import 'package:carecart/src/features/home/home_screen.dart';
import 'package:carecart/src/features/profile/profile_page.dart';
import 'package:carecart/src/state/main_app_state.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';

import 'support/fake_backend.dart';

void main() {
  testWidgets('system Back walks the screen stack, then needs a confirm to exit',
      (tester) async {
    tester.view.physicalSize = const Size(430, 920);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final container = ProviderContainer(overrides: fakeBackendOverrides());
    addTearDown(container.dispose);
    final app = container.read(mainAppProvider.notifier);

    await tester.pumpWidget(UncontrolledProviderScope(
      container: container,
      child: const MaterialApp(home: MainAppShell()),
    ));
    await tester.pumpAndSettle();

    // home -> fit -> profile
    app.goFit();
    await tester.pumpAndSettle();
    app.goProfile();
    await tester.pumpAndSettle();
    expect(find.byType(ProfilePage), findsOneWidget);

    // Back: profile -> fit
    await tester.binding.handlePopRoute();
    await tester.pumpAndSettle();
    expect(find.byType(FitScreen), findsOneWidget);
    expect(find.byType(ProfilePage), findsNothing);

    // Back: fit -> home
    await tester.binding.handlePopRoute();
    await tester.pumpAndSettle();
    expect(find.byType(HomeScreen), findsOneWidget);
    expect(container.read(mainAppProvider).screen, MainScreen.home);

    // Back at the root: app not gone — a hint SnackBar instead
    await tester.binding.handlePopRoute();
    await tester.pump();
    expect(find.text('Press back again to exit'), findsOneWidget);
    expect(find.byType(HomeScreen), findsOneWidget);
  });
}
