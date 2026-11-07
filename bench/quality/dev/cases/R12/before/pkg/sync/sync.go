func Sync(ctx context.Context, c *Client) error {
	items, err := c.List(ctx)
	if err != nil {
		return fmt.Errorf("list: %w", err)
	}
	return c.Push(ctx, items)
}
