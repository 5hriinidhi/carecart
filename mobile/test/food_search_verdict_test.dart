// A search hit (no barcode) can be scored exactly like a live barcode scan —
// `FoodScreen`'s "Check my verdict" button posts the item's ingredients +
// nutriments straight to POST /scan/verdict and lands on the real ResultScreen.

import 'package:carecart/src/core/foods_api.dart';
import 'package:carecart/src/core/product_api.dart';
import 'package:carecart/src/features/facts/food_screen.dart';
import 'package:carecart/src/features/result/result_screen.dart';
import 'package:carecart/src/features/search/search_screen.dart';
import 'package:carecart/src/state/verdict_events.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_riverpod/misc.dart' show Override;
import 'package:flutter_test/flutter_test.dart';

import 'support/fake_backend.dart';

final _hit = const FoodHit(
  name: 'Hide & Seek',
  kind: 'packaged',
  brand: 'Parle',
  ingredientsText: 'Refined wheat flour, sugar, cocoa solids',
  servingSize: '100 g',
  nutriments: {'sugars_g_100g': 32.5, 'sodium_mg_100g': 114.0},
);

final _verdict = ScanVerdict.fromJson(const {
  'score': 62,
  'tier': 'caution',
  'hard_stop': false,
  'reasons': [
    {
      'kind': 'diet_preference',
      'severity': 'high',
      'points': 28,
      'title': 'High sugar for your "Low sugar" preference',
    }
  ],
  'medications': <Map<String, dynamic>>[],
  'risk_compounds': {'added_sugar': 0.9},
  'unverified': <String>[],
  'unverified_count': 0,
});

Future<void> _openFoodScreen(WidgetTester tester, {required List<Override> extra}) async {
  tester.view.physicalSize = const Size(430, 1400);
  tester.view.devicePixelRatio = 1.0;
  addTearDown(tester.view.reset);

  final container = ProviderContainer(overrides: [
    ...fakeBackendOverrides(foods: FakeFoodsApi(hits: [_hit])),
    ...extra,
  ]);
  addTearDown(container.dispose);

  await tester.pumpWidget(UncontrolledProviderScope(
    container: container,
    child: const MaterialApp(home: SearchScreen()),
  ));
  await tester.pumpAndSettle();

  await tester.enterText(find.byKey(const Key('food-search-field')), 'hide');
  await tester.pump(const Duration(milliseconds: 350));
  await tester.pumpAndSettle();
  await tester.tap(find.text('Hide & Seek'));
  await tester.pumpAndSettle();
  expect(find.byType(FoodScreen), findsOneWidget);
}

void main() {
  testWidgets('Check my verdict scores the searched food and opens ResultScreen',
      (tester) async {
    Future<ScanVerdictOutcome> verdictCall({
      required List<String> ingredients,
      Map<String, num> nutriments = const {},
      String? barcode,
      String? productName,
      double? servingSizeG,
    }) async {
      expect(ingredients, ['Refined wheat flour', 'sugar', 'cocoa solids']);
      expect(nutriments['sugars_g_100g'], 32.5);
      expect(barcode, isNull); // a search hit has no barcode
      expect(productName, 'Hide & Seek');
      expect(servingSizeG, 100.0); // parsed from the hit's "100 g" serving size
      return ScanVerdictReady(_verdict);
    }

    await _openFoodScreen(tester, extra: [
      scanVerdictProvider.overrideWithValue(verdictCall),
    ]);

    await tester.tap(find.byKey(const Key('food-check-verdict-button')));
    await tester.pumpAndSettle();

    expect(find.byType(ResultScreen), findsOneWidget);
    expect(find.text('62'), findsOneWidget);
    expect(find.textContaining('Low sugar" preference'), findsOneWidget);
  });

  testWidgets('a failed score shows an inline error and stays on the facts screen',
      (tester) async {
    await _openFoodScreen(tester, extra: [
      scanVerdictProvider.overrideWithValue(({
        required List<String> ingredients,
        Map<String, num> nutriments = const {},
        String? barcode,
        String? productName,
        double? servingSizeG,
      }) async =>
          const ScanVerdictFailed("Couldn't score this product.")),
    ]);

    await tester.tap(find.byKey(const Key('food-check-verdict-button')));
    await tester.pumpAndSettle();

    expect(find.byType(ResultScreen), findsNothing);
    expect(find.byKey(const Key('food-verdict-error')), findsOneWidget);
  });

  testWidgets('a successful score emits a VerdictEvent with no barcode', (tester) async {
    tester.view.physicalSize = const Size(430, 1400);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final container = ProviderContainer(overrides: [
      ...fakeBackendOverrides(foods: FakeFoodsApi(hits: [_hit])),
      scanVerdictProvider.overrideWithValue(({
        required List<String> ingredients,
        Map<String, num> nutriments = const {},
        String? barcode,
        String? productName,
        double? servingSizeG,
      }) async =>
          ScanVerdictReady(_verdict)),
    ]);
    addTearDown(container.dispose);

    await tester.pumpWidget(UncontrolledProviderScope(
      container: container,
      child: const MaterialApp(home: SearchScreen()),
    ));
    await tester.pumpAndSettle();
    await tester.enterText(find.byKey(const Key('food-search-field')), 'hide');
    await tester.pump(const Duration(milliseconds: 350));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Hide & Seek'));
    await tester.pumpAndSettle();

    expect(container.read(verdictEventProvider), isNull);
    await tester.tap(find.byKey(const Key('food-check-verdict-button')));
    await tester.pumpAndSettle();

    final ev = container.read(verdictEventProvider);
    expect(ev, isNotNull);
    expect(ev!.barcode, isNull);
    expect(ev.productName, 'Hide & Seek');
  });
}
