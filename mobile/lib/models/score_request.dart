class Meld {
  final String type;
  final List<String> tiles;
  final bool open;

  Meld({required this.type, required this.tiles, required this.open});

  Map<String, dynamic> toJson() => {'type': type, 'tiles': tiles, 'open': open};
}

class HandInput {
  final List<String> extractedTiles;
  final List<String> closedTiles;
  final List<Meld> melds;
  final String winTile;

  HandInput({
    this.extractedTiles = const [],
    required this.closedTiles,
    required this.melds,
    required this.winTile,
  });

  Map<String, dynamic> toJson() => {
    'extracted_tiles': extractedTiles,
    'closed_tiles': closedTiles,
    'melds': melds.map((m) => m.toJson()).toList(),
    'win_tile': winTile,
  };
}

class ContextInput {
  final String winType;
  final bool isDealer;
  final String roundWind;
  final String seatWind;
  final bool riichi;
  final bool doubleRiichi;
  final bool ippatsu;
  final bool haitei;
  final bool houtei;
  final bool rinshan;
  final bool chankan;
  final bool chiihou;
  final bool tenhou;
  final List<String> doraIndicators;
  final List<String> uraDoraIndicators;
  final int akaDora;
  final int honba;
  final int kyotaku;

  ContextInput({
    this.winType = 'tsumo',
    this.isDealer = false,
    this.roundWind = 'E',
    this.seatWind = 'S',
    this.riichi = false,
    this.doubleRiichi = false,
    this.ippatsu = false,
    this.haitei = false,
    this.houtei = false,
    this.rinshan = false,
    this.chankan = false,
    this.chiihou = false,
    this.tenhou = false,
    this.doraIndicators = const [],
    this.uraDoraIndicators = const [],
    this.akaDora = 0,
    this.honba = 0,
    this.kyotaku = 0,
  });

  ContextInput copyWith({
    String? winType,
    bool? isDealer,
    String? roundWind,
    String? seatWind,
    bool? riichi,
    bool? doubleRiichi,
    bool? ippatsu,
    bool? haitei,
    bool? houtei,
    bool? rinshan,
    bool? chankan,
    bool? chiihou,
    bool? tenhou,
    List<String>? doraIndicators,
    List<String>? uraDoraIndicators,
    int? akaDora,
    int? honba,
    int? kyotaku,
  }) {
    return ContextInput(
      winType: winType ?? this.winType,
      isDealer: isDealer ?? this.isDealer,
      roundWind: roundWind ?? this.roundWind,
      seatWind: seatWind ?? this.seatWind,
      riichi: riichi ?? this.riichi,
      doubleRiichi: doubleRiichi ?? this.doubleRiichi,
      ippatsu: ippatsu ?? this.ippatsu,
      haitei: haitei ?? this.haitei,
      houtei: houtei ?? this.houtei,
      rinshan: rinshan ?? this.rinshan,
      chankan: chankan ?? this.chankan,
      chiihou: chiihou ?? this.chiihou,
      tenhou: tenhou ?? this.tenhou,
      doraIndicators: doraIndicators ?? this.doraIndicators,
      uraDoraIndicators: uraDoraIndicators ?? this.uraDoraIndicators,
      akaDora: akaDora ?? this.akaDora,
      honba: honba ?? this.honba,
      kyotaku: kyotaku ?? this.kyotaku,
    );
  }

  Map<String, dynamic> toJson() => {
    'win_type': winType,
    'is_dealer': isDealer,
    'round_wind': roundWind,
    'seat_wind': seatWind,
    'riichi': riichi,
    'double_riichi': doubleRiichi,
    'ippatsu': ippatsu,
    'haitei': haitei,
    'houtei': houtei,
    'rinshan': rinshan,
    'chankan': chankan,
    'chiihou': chiihou,
    'tenhou': tenhou,
    'dora_indicators': doraIndicators,
    'ura_dora_indicators': uraDoraIndicators,
    'aka_dora_count': akaDora,
    'honba': honba,
    'kyotaku': kyotaku,
  };
}

class RuleSet {
  final String variant;
  bool get isSanma => variant == "sanma";
  String get variantLabel => isSanma ? "3人麻雀" : "4人麻雀";
  final bool akaAri;
  final bool kuitanAri;
  final bool doubleYakumanAri;
  final bool kazoeYakumanAri;
  final int renpuFu;

  /// Points per 本場 on a three-player ron (200 or 300).
  final int sanmaRonHonba;

  const RuleSet({
    this.variant = "yonma",
    this.akaAri = true,
    this.kuitanAri = true,
    this.doubleYakumanAri = true,
    this.kazoeYakumanAri = true,
    this.renpuFu = 4,
    this.sanmaRonHonba = 200,
  });

  Map<String, dynamic> toJson() => {
    'variant': variant,
    'aka_ari': akaAri,
    'kuitan_ari': kuitanAri,
    'double_yakuman_ari': doubleYakumanAri,
    'kazoe_yakuman_ari': kazoeYakumanAri,
    'renpu_fu': renpuFu,
    'sanma_ron_honba': sanmaRonHonba,
  };

  factory RuleSet.fromJson(Map<String, dynamic> json) => RuleSet(
    variant: json["variant"] as String? ?? "yonma",
    akaAri: json['aka_ari'] as bool? ?? true,
    kuitanAri: json['kuitan_ari'] as bool? ?? true,
    doubleYakumanAri: json['double_yakuman_ari'] as bool? ?? true,
    kazoeYakumanAri: json['kazoe_yakuman_ari'] as bool? ?? true,
    renpuFu: json['renpu_fu'] as int? ?? 4,
    sanmaRonHonba: json['sanma_ron_honba'] as int? ?? 200,
  );

  RuleSet copyWith({
    String? variant,
    bool? akaAri,
    bool? kuitanAri,
    bool? doubleYakumanAri,
    bool? kazoeYakumanAri,
    int? renpuFu,
    int? sanmaRonHonba,
  }) => RuleSet(
    variant: variant ?? this.variant,
    akaAri: akaAri ?? this.akaAri,
    kuitanAri: kuitanAri ?? this.kuitanAri,
    doubleYakumanAri: doubleYakumanAri ?? this.doubleYakumanAri,
    kazoeYakumanAri: kazoeYakumanAri ?? this.kazoeYakumanAri,
    renpuFu: renpuFu ?? this.renpuFu,
    sanmaRonHonba: sanmaRonHonba ?? this.sanmaRonHonba,
  );
}

class MahjongRuleSettings {
  const MahjongRuleSettings({
    this.rules = const RuleSet(),
    this.tobiEnd = true,
    this.chipsEnabled = false,
    this.openHandChipsEnabled = true,
  });

  final RuleSet rules;
  final bool tobiEnd;
  final bool chipsEnabled;
  final bool openHandChipsEnabled;

  factory MahjongRuleSettings.fromJson(Map<String, dynamic> json) =>
      MahjongRuleSettings(
        rules: RuleSet.fromJson(
          Map<String, dynamic>.from(json['rules'] as Map? ?? const {}),
        ),
        tobiEnd: json['tobi_end'] as bool? ?? true,
        chipsEnabled: json['chips_enabled'] as bool? ?? false,
        openHandChipsEnabled: json['open_hand_chips_enabled'] as bool? ?? true,
      );

  Map<String, dynamic> toJson() => {
    'version': 1,
    'rules': rules.toJson(),
    'tobi_end': tobiEnd,
    'chips_enabled': chipsEnabled,
    'open_hand_chips_enabled': openHandChipsEnabled,
  };

  MahjongRuleSettings copyWith({
    RuleSet? rules,
    bool? tobiEnd,
    bool? chipsEnabled,
    bool? openHandChipsEnabled,
  }) => MahjongRuleSettings(
    rules: rules ?? this.rules,
    tobiEnd: tobiEnd ?? this.tobiEnd,
    chipsEnabled: chipsEnabled ?? this.chipsEnabled,
    openHandChipsEnabled: openHandChipsEnabled ?? this.openHandChipsEnabled,
  );
}

class ScoreRequest {
  final HandInput hand;
  final ContextInput context;
  final RuleSet rules;

  ScoreRequest({
    required this.hand,
    required this.context,
    required this.rules,
  });

  Map<String, dynamic> toJson() => {
    'hand': hand.toJson(),
    'context': context.toJson(),
    'rules': rules.toJson(),
  };
}
