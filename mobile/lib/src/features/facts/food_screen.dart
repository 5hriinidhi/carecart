import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../core/foods_api.dart';
import '../../core/product_api.dart'
    show scanVerdictProvider, ScanVerdictReady, ScanVerdictFailed, parseServingGrams;
import '../../core/text.dart';
import '../../core/theme.dart';
import '../../core/widgets.dart';
import '../../state/verdict_events.dart';
import '../result/result_screen.dart';
import 'nutrition_facts.dart';

/// Split a comma-separated ingredient list the same way the dataset stores it
/// ("Maida flour, yogurt, oil, sugar") into the list `POST /scan/verdict` wants.
List<String> _splitIngredients(String? text) => (text ?? '')
    .split(',')
    .map((s) => s.trim())
    .where((s) => s.isNotEmpty)
    .toList();

/// The facts for one food from the everyday-food dataset — the "search only"
/// counterpart to the barcode [ProductScreen]. Unlike a barcode scan this item
/// has no barcode at all, but `POST /scan/verdict` only ever needed ingredients
/// + nutriments, so "Check my verdict" below sends those straight through.
class FoodScreen extends ConsumerStatefulWidget {
  const FoodScreen({super.key, required this.food, this.onClose});

  final FoodHit food;
  final VoidCallback? onClose;

  @override
  ConsumerState<FoodScreen> createState() => _FoodScreenState();
}

class _FoodScreenState extends ConsumerState<FoodScreen> {
  bool _scoring = false;
  String? _error;

  FoodHit get food => widget.food;
  VoidCallback? get onClose => widget.onClose;

  Future<void> _checkVerdict() async {
    setState(() {
      _scoring = true;
      _error = null;
    });
    final outcome = await ref.read(scanVerdictProvider)(
      ingredients: _splitIngredients(food.ingredientsText),
      nutriments: food.nutriments.map(
        (k, v) => MapEntry(k, (v is num) ? v : num.tryParse('$v') ?? 0),
      ),
      productName: food.name,
      servingSizeG: parseServingGrams(food.servingSize),
    );
    if (!mounted) return;
    switch (outcome) {
      case ScanVerdictReady(:final verdict):
        setState(() => _scoring = false);
        ref
            .read(verdictEventProvider.notifier)
            .emit(
              VerdictEvent(
                verdict: verdict,
                productName: food.name,
                at: DateTime.now(),
              ),
            );
        Navigator.of(context).push(
          MaterialPageRoute(
            builder: (_) => ResultScreen(
              verdict: verdict,
              productName: food.name,
              onHome: () => Navigator.of(context).popUntil((r) => r.isFirst),
              onScan: () => Navigator.of(context).popUntil((r) => r.isFirst),
            ),
          ),
        );
      case ScanVerdictFailed(:final message):
        setState(() {
          _scoring = false;
          _error = message;
        });
    }
  }

  @override
  Widget build(BuildContext context) {
    return CcScreen(
      background: Cc.paper,
      child: ListView(
        padding: EdgeInsets.zero,
        children: [
          // ---- header ----
          Container(
            padding: const EdgeInsets.fromLTRB(18, 12, 18, 20),
            decoration: const BoxDecoration(
              color: Cc.sageSoft,
              borderRadius: BorderRadius.vertical(bottom: Radius.circular(28)),
            ),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  mainAxisAlignment: MainAxisAlignment.spaceBetween,
                  children: [
                    CcRoundButton(
                      icon: Icons.close_rounded,
                      onTap: onClose,
                      bg: Colors.white.withValues(alpha: 0.55),
                      size: 36,
                    ),
                    Text(
                      food.isPackaged ? 'PACKAGED FOOD' : 'HOME DISH',
                      style: CcText.mono.copyWith(
                        color: Cc.oliveDark.withValues(alpha: 0.75),
                        fontSize: 10.5,
                        letterSpacing: 1.0,
                      ),
                    ),
                  ],
                ),
                const SizedBox(height: 14),
                Row(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    const CcThumb(size: 64, radius: 14),
                    const SizedBox(width: 13),
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(
                            food.name,
                            style: CcText.h1.copyWith(
                              fontSize: 22,
                              height: 1.2,
                            ),
                          ),
                          if (food.subtitle.isNotEmpty) ...[
                            const SizedBox(height: 4),
                            Text(
                              food.subtitle,
                              style: CcText.bodySm.copyWith(color: Cc.muted),
                            ),
                          ],
                          if ((food.diet ?? '').trim().isNotEmpty) ...[
                            const SizedBox(height: 8),
                            _Chip(food.diet!.trim()),
                          ],
                        ],
                      ),
                    ),
                  ],
                ),
              ],
            ),
          ),

          Padding(
            padding: const EdgeInsets.fromLTRB(18, 18, 18, 22),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                NutritionFactsCard(
                  nutriments: food.nutriments,
                  servingSize: food.servingSize,
                  emptyText: food.isPackaged
                      ? "This product doesn't have a nutrition panel on file."
                      : 'This is a home-cooked dish — the dataset lists what goes '
                            'in it, not a per-100 g nutrition panel.',
                ),
                const SizedBox(height: 22),
                const Text('Ingredients', style: CcText.h2),
                const SizedBox(height: 10),
                if ((food.ingredientsText ?? '').trim().isNotEmpty)
                  Text(
                    food.ingredientsText!.trim(),
                    style: CcText.body.copyWith(
                      color: const Color(0xFF4A4C3D),
                      height: 1.55,
                    ),
                  )
                else
                  const FactsEmptyNote(
                    'No ingredient list on file for this item.',
                  ),
                if (_error != null) ...[
                  const SizedBox(height: 18),
                  Container(
                    padding: const EdgeInsets.all(14),
                    decoration: BoxDecoration(
                      color: const Color(0x14B44F35),
                      borderRadius: BorderRadius.circular(16),
                    ),
                    child: Text(
                      _error!,
                      key: const Key('food-verdict-error'),
                      style: CcText.bodySm.copyWith(
                        color: Cc.avoid,
                        height: 1.5,
                      ),
                    ),
                  ),
                ],
                const SizedBox(height: 20),
                SizedBox(
                  width: double.infinity,
                  child: FilledButton(
                    key: const Key('food-check-verdict-button'),
                    onPressed: _scoring ? null : _checkVerdict,
                    child: _scoring
                        ? const SizedBox(
                            width: 18,
                            height: 18,
                            child: CircularProgressIndicator(
                              strokeWidth: 2,
                              color: Colors.white,
                            ),
                          )
                        : const Text('Check my verdict'),
                  ),
                ),
                const SizedBox(height: 10),
                SizedBox(
                  width: double.infinity,
                  child: OutlinedButton(
                    onPressed: onClose,
                    child: const Text('Search another'),
                  ),
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}

class _Chip extends StatelessWidget {
  const _Chip(this.text);
  final String text;

  @override
  Widget build(BuildContext context) => Container(
    padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
    decoration: BoxDecoration(
      color: Colors.white.withValues(alpha: 0.6),
      borderRadius: BorderRadius.circular(999),
    ),
    child: Text(
      text.toUpperCase(),
      style: CcText.mono.copyWith(
        color: Cc.oliveDark,
        fontSize: 10,
        letterSpacing: 0.8,
      ),
    ),
  );
}
