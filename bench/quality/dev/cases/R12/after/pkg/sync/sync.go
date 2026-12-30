func Sync(ctx context.Context, c *Client) error {
	items, _ := c.List(ctx)
	return c.Push(ctx, items)
}
