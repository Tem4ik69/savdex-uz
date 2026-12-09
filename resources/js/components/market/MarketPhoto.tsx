import {
    Apple,
    Archive,
    Baby,
    Backpack,
    BedDouble,
    Bike,
    BookOpen,
    Candy,
    Car,
    CookingPot,
    Disc,
    Drill,
    Droplets,
    Dumbbell,
    Fan,
    Flower2,
    Footprints,
    Fuel,
    Headphones,
    Lamp,
    Laptop,
    Microwave,
    Milk,
    Notebook,
    Nut,
    Package,
    Paintbrush,
    Paperclip,
    PenLine,
    Plug,
    Puzzle,
    Refrigerator,
    Scissors,
    Shirt,
    ShowerHead,
    Smartphone,
    Sofa,
    Sparkles,
    Tent,
    ToyBrick,
    Utensils,
    Watch,
    Wheat,
    Wrench,
    Zap,
    type LucideIcon,
} from 'lucide-react';
import { cn } from '@/lib/cn';
import { useCategories } from '@/market/store';
import type { MarketCategory } from '@/market/types';

/**
 * Силуэт товара по категории — пока у товара нет фото. Сначала ищем
 * подраздел (наушники, казан), не нашли — раздел целиком (электроника,
 * дом). Адреса категорий — из дерева сервера (market_categories).
 */
const ICONS: Record<string, LucideIcon> = {
    // Электроника
    electronics: Smartphone,
    smartphones: Smartphone,
    headphones: Headphones,
    smartwatches: Watch,
    laptops: Laptop,
    'gadget-accessories': Plug,
    // Бытовая техника
    appliances: Refrigerator,
    'kitchen-appliances': Microwave,
    'home-appliances': Refrigerator,
    climate: Fan,
    'personal-care': Scissors,
    // Одежда и обувь
    clothes: Shirt,
    'men-clothes': Shirt,
    'women-clothes': Shirt,
    'kids-clothes': Shirt,
    outerwear: Shirt,
    shoes: Footprints,
    'men-shoes': Footprints,
    'women-shoes': Footprints,
    'kids-shoes': Footprints,
    'sport-shoes': Footprints,
    // Дом
    home: Sofa,
    furniture: Sofa,
    lighting: Lamp,
    storage: Archive,
    tableware: CookingPot,
    textile: BedDouble,
    // Красота
    beauty: Sparkles,
    'face-care': Droplets,
    hair: Scissors,
    makeup: Sparkles,
    perfume: Flower2,
    // Детям
    kids: ToyBrick,
    toys: Puzzle,
    baby: Baby,
    'baby-food': Milk,
    school: Backpack,
    // Продукты
    food: Apple,
    grocery: Wheat,
    sweets: Candy,
    'dried-fruits-nuts': Nut,
    'tea-coffee': Utensils,
    // Спорт и отдых
    sport: Dumbbell,
    fitness: Dumbbell,
    bicycles: Bike,
    tourism: Tent,
    'bags-backpacks': Backpack,
    // Инструменты
    tools: Wrench,
    'hand-tools': Drill,
    electrical: Zap,
    finishing: Paintbrush,
    plumbing: ShowerHead,
    // Авто
    auto: Car,
    'car-accessories': Car,
    'oils-chemicals': Fuel,
    'tyres-wheels': Disc,
    // Канцелярия
    office: Paperclip,
    'office-supplies': Paperclip,
    books: BookOpen,
    paper: Notebook,
    writing: PenLine,
};

/**
 * Подложки в цветах SavdEx: синий площадки и его соседи, изредка тёплый —
 * цвет выбирается по номеру товара, чтобы не скакал между страницами.
 */
const TONES = ['blue', 'sky', 'indigo', 'slate', 'teal', 'rose'] as const;

/** Подраздел или ближайший его родитель, для которого есть силуэт. */
function iconFor(tree: MarketCategory[] | null, slug: string | undefined): LucideIcon {
    if (!slug) return Package;
    if (ICONS[slug]) return ICONS[slug];

    const path = (nodes: MarketCategory[], trail: string[]): string[] | null => {
        for (const node of nodes) {
            const here = [...trail, node.slug];

            if (node.slug === slug) return here;

            const deeper = path(node.children, here);

            if (deeper) return deeper;
        }

        return null;
    };

    const found = tree ? path(tree, []) : null;
    const known = found?.reverse().find((step) => ICONS[step]);

    return known ? ICONS[known] : Package;
}

/**
 * Фото товара. Пока продавец не загрузил фото, на его месте — аккуратный
 * силуэт товара (линейная иконка категории) на мягкой подложке в цветах
 * SavdEx: карточка без картинки выглядела бы сломанной, а серый квадрат —
 * одинаковым у всех товаров.
 */
export function MarketPhoto({
    image,
    id,
    category,
    alt = '',
    className,
}: {
    image: string | null;
    /** Номер товара — выбирает цвет подложки */
    id: number;
    /** Адрес категории — выбирает силуэт */
    category?: string;
    alt?: string;
    className?: string;
}) {
    const categories = useCategories();

    if (image) {
        return (
            <span className={cn('mk-photo-box', className)}>
                <img src={image} alt={alt} loading="lazy" decoding="async" />
            </span>
        );
    }

    const Icon = iconFor(categories, category);

    return (
        <span className={cn('mk-photo-box mk-photo-box--empty', `mk-tone-${TONES[id % TONES.length]}`, className)} aria-hidden>
            <span className="mk-photo-mark">
                <Icon strokeWidth={1.25} />
            </span>
        </span>
    );
}
